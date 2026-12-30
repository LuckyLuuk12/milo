"""Command generator that makes sure Milo always answers.

It works around two ways the command LLM leaves Milo without a real reply:

1. The LLM answers with just a flow name (e.g. "keep_talking") instead of a
   command like "start flow keep_talking". Rasa cannot parse that and falls
   back to "could you say that another way?". Bare flow names are now read
   as "start flow <name>".

2. When no flow is running (for example right after a support flow
   finished), the LLM sometimes returns only SetSlot commands, or something
   that cannot be parsed at all. Rasa then says nothing, or asks the user to
   rephrase. In both cases the keep_talking flow is started instead, so
   Milo responds to the message in the context of the conversation. Slots
   that were set are kept, so a later flow can reuse them. When the LLM
   deliberately answers "cannot handle", that answer is kept, so Milo can
   say it can't help with that.

It also restarts the conversation when the "Start a new chat" button
payload (NEW_CHAT_PAYLOAD) arrives as text, for channels other than the
Svelte frontend (which handles that button itself).
"""

import re
from typing import Any, List, Optional

import structlog
from rasa.dialogue_understanding.commands import (
    CannotHandleCommand,
    Command,
    RestartCommand,
    SetSlotCommand,
    StartFlowCommand,
)
from rasa.dialogue_understanding.generator.single_step.compact_llm_command_generator import (  # noqa: E501
    CompactLLMCommandGenerator,
)
from rasa.dialogue_understanding.stack.utils import top_user_flow_frame
from rasa.engine.recipes.default_recipe import DefaultV1Recipe
from rasa.shared.core.flows import FlowsList
from rasa.shared.core.trackers import DialogueStateTracker
from rasa.shared.nlu.constants import TEXT
from rasa.shared.nlu.training_data.message import Message

structlogger = structlog.get_logger()

# The flow that answers a message when nothing else would.
FALLBACK_FLOW = "keep_talking"

# Payload of the "Start a new chat" buttons in domain.yml.
NEW_CHAT_PAYLOAD = "__milo_new_chat__"

# Reason marking a CannotHandleCommand that this generator made because the
# LLM output was empty or could not be parsed, as opposed to the LLM
# answering "cannot handle" itself. It never leaves this class.
_UNPARSEABLE_REASON = "milo_unparseable_llm_output"

# Text the LLM sometimes puts around a bare flow name, e.g. "- `keep_talking`."
_LINE_PREFIX = re.compile(r"^\s*(?:[-*]\s*)?(?:start\s*(?:flow)?\s*)?", re.IGNORECASE)
_WRAPPING = " \t`'\"().,:;"


def flows_from_bare_names(
    actions: Optional[str], flows: FlowsList
) -> List[Command]:
    """Read lines that only name a user flow as StartFlow commands."""
    commands: List[Command] = []

    for line in (actions or "").splitlines():
        name = _LINE_PREFIX.sub("", line).strip(_WRAPPING)

        if (
            name
            and not name.startswith("pattern_")
            and flows.flow_by_id(name) is not None
            and all(getattr(c, "flow", None) != name for c in commands)
        ):
            commands.append(StartFlowCommand(flow=name))

    return commands


@DefaultV1Recipe.register(
    [DefaultV1Recipe.ComponentType.COMMAND_GENERATOR],
    is_trainable=True,
)
class MiloCommandGenerator(CompactLLMCommandGenerator):
    @classmethod
    def parse_commands(
        cls,
        actions: Optional[str],
        tracker: DialogueStateTracker,
        flows: FlowsList,
    ) -> List[Command]:
        commands = super().parse_commands(actions, tracker, flows)

        if not commands:
            commands = flows_from_bare_names(actions, flows)

            if commands:
                structlogger.debug(
                    "milo_command_generator.parsed_bare_flow_names",
                    actions=actions,
                    commands=commands,
                )

        return commands

    async def _predict_commands(
        self,
        message: Message,
        flows: FlowsList,
        tracker: Optional[DialogueStateTracker] = None,
    ) -> List[Command]:
        commands = await super()._predict_commands(message, flows, tracker)

        # Rasa turns an empty result into a plain CannotHandleCommand, which
        # looks the same as the LLM answering "cannot handle". Mark it so
        # predict_commands can tell the two apart.
        if not commands:
            return [CannotHandleCommand(reason=_UNPARSEABLE_REASON)]

        return commands

    async def predict_commands(
        self,
        message: Message,
        flows: FlowsList,
        tracker: Optional[DialogueStateTracker] = None,
        **kwargs: Any,
    ) -> List[Command]:
        if (message.get(TEXT) or "").strip() == NEW_CHAT_PAYLOAD:
            structlogger.debug("milo_command_generator.new_chat_payload")
            return [RestartCommand()]

        commands = await super().predict_commands(
            message, flows, tracker, **kwargs
        )
        unparseable = any(is_unparseable(c) for c in commands)
        # Outside this class it is an ordinary CannotHandleCommand.
        commands = [
            CannotHandleCommand() if is_unparseable(c) else c for c in commands
        ]

        if (
            tracker is None
            or not commands
            or top_user_flow_frame(tracker.stack) is not None
            or flows.flow_by_id(FALLBACK_FLOW) is None
        ):
            return commands

        # Nothing is running and the LLM only set slots: nothing would reply.
        if all(isinstance(c, SetSlotCommand) for c in commands):
            structlogger.debug(
                "milo_command_generator.fallback.only_slots", flow=FALLBACK_FLOW
            )
            return [*commands, StartFlowCommand(flow=FALLBACK_FLOW)]

        # Nothing is running and the LLM output could not be used: keep the
        # conversation going instead of asking the user to rephrase. A
        # "cannot handle" the LLM chose itself is kept.
        if unparseable:
            structlogger.debug(
                "milo_command_generator.fallback.unparseable",
                flow=FALLBACK_FLOW,
            )
            return [StartFlowCommand(flow=FALLBACK_FLOW)]

        return commands


def is_unparseable(command: Command) -> bool:
    """Return True for the marker made by MiloCommandGenerator._predict_commands."""
    return (
        isinstance(command, CannotHandleCommand)
        and command.reason == _UNPARSEABLE_REASON
    )
