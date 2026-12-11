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
   that were set are kept, so a later flow can reuse them.
"""

import re
from typing import Any, List, Optional

import structlog
from rasa.dialogue_understanding.commands import (
    CannotHandleCommand,
    Command,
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
from rasa.shared.nlu.training_data.message import Message

structlogger = structlog.get_logger()

# The flow that answers a message when nothing else would.
FALLBACK_FLOW = "keep_talking"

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

    async def predict_commands(
        self,
        message: Message,
        flows: FlowsList,
        tracker: Optional[DialogueStateTracker] = None,
        **kwargs: Any,
    ) -> List[Command]:
        commands = await super().predict_commands(
            message, flows, tracker, **kwargs
        )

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
        # conversation going instead of asking the user to rephrase.
        if all(isinstance(c, CannotHandleCommand) for c in commands):
            structlogger.debug(
                "milo_command_generator.fallback.cannot_handle",
                flow=FALLBACK_FLOW,
            )
            return [StartFlowCommand(flow=FALLBACK_FLOW)]

        return commands
