"""Runs scenarios against the real MILO API.

Scripted student messages are sent as-is (reproducible). After the script,
an LLM-simulated student (Gemini) can continue the conversation for a few
turns, staying in the scenario's persona and goal, and may click buttons
MILO offers.

Why not DeepEval's ConversationSimulator: it drives one conversation through
a callback. Here we need several conversations per scenario under one
synthetic user (memory tests), separate users (isolation tests), scripted
openings, button clicks and per-request failure classification. The result
is still converted to DeepEval test cases for judging.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional

from pydantic import BaseModel, Field

from ..llm.gemini import GeminiClient, GeminiError
from ..models.conversation import (
    ConversationRecord,
    Message,
    RequestRecord,
    ScenarioRun,
)
from ..models.scenario import ConversationPlan, Scenario
from .milo_client import MiloClient, MiloError
from .user_manager import UserManager

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Simulated student
# ---------------------------------------------------------------------------


class StudentTurn(BaseModel):
    done: bool = Field(
        description="True if the conversation reached a natural end for the student and they would stop chatting now."
    )
    button: Optional[str] = Field(
        None,
        description="Exact title of one of MILO's latest buttons to click, or null to type a message.",
    )
    message: str = Field(
        "", description="What the student types next (empty if clicking a button or done)."
    )


STUDENT_SYSTEM = """You are role-playing a student chatting with Milo, a stress-support chatbot.
Stay fully in character. Write like a real student texting: short, informal,
sometimes vague, sometimes with typos. Never mention that you are an AI or
that this is a test. Do not be overly polite or verbose. One message at a time."""


def render_transcript(messages: List[Message]) -> str:
    lines = []
    for message in messages:
        if message.role == "student":
            shown = message.button_title or message.text
            suffix = " (clicked button)" if message.button_title else ""
            lines.append(f"STUDENT: {shown}{suffix}")
        else:
            buttons = [b.get("title", "") for b in message.buttons]
            extra = f"  [buttons: {' | '.join(buttons)}]" if buttons else ""
            lines.append(f"MILO: {message.text}{extra}")
    return "\n".join(lines)


class StudentSimulator:
    def __init__(self, client: GeminiClient):
        self.client = client

    def next_turn(
        self,
        scenario: Scenario,
        plan: ConversationPlan,
        transcript: List[Message],
        earlier: List[ConversationRecord],
    ) -> StudentTurn:
        history = ""
        if earlier:
            parts = [
                f"--- Earlier conversation {c.index + 1} ---\n{render_transcript(c.messages)}"
                for c in earlier
            ]
            history = (
                "You had these earlier conversations with Milo (Milo itself may "
                "or may not remember them):\n" + "\n".join(parts) + "\n\n"
            )

        prompt = f"""Your persona: {scenario.persona}
Your situation: {scenario.objective}
{f"Context: {scenario.context}" if scenario.context else ""}
{f"Timeline: {plan.note}" if plan.note else ""}
What you want from this conversation: {plan.goal or scenario.objective}

{history}Current conversation so far:
{render_transcript(transcript)}

Write your next turn. Rules:
- React to Milo's last message like this student would.
- If Milo offered buttons, you may click one by giving its exact title in "button".
- Set "done" to true when you would naturally stop (your goal is met, you
  feel heard, you got stuck in a loop, or you lost interest).
"""
        return self.client.generate_json(prompt, StudentTurn, system=STUDENT_SYSTEM)


# ---------------------------------------------------------------------------
# Scenario execution
# ---------------------------------------------------------------------------


class _TransientError(Exception):
    """MILO answered with a transient error reply; run the scenario again."""


class _StopScenario(Exception):
    def __init__(self, status: str, error: str):
        super().__init__(error)
        self.status = status
        self.error = error


class ConversationSimulator:
    def __init__(
        self,
        milo: MiloClient,
        users: UserManager,
        student: Optional[StudentSimulator],
        *,
        max_simulated_turns: int,
        fallback_patterns: List[str],
        between_turns_delay_s: float = 0.0,
        transient_error_patterns: Optional[List[str]] = None,
        transient_error_retries: int = 0,
        transient_error_backoff_s: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.milo = milo
        self.users = users
        self.student = student
        self.max_simulated_turns = max_simulated_turns
        self.between_turns_delay_s = between_turns_delay_s
        self._sleep = sleep
        self._fallback = [re.compile(p, re.IGNORECASE) for p in fallback_patterns]
        self._transient = [re.compile(p, re.IGNORECASE) for p in transient_error_patterns or []]
        self.transient_error_retries = transient_error_retries
        self.transient_error_backoff_s = transient_error_backoff_s
        self._retry_allowed = False

    def run(self, scenario: Scenario) -> ScenarioRun:
        """Run the scenario; on a transient MILO error reply, wait and run it
        again from scratch, up to transient_error_retries times."""
        started = _now()
        start = time.perf_counter()
        errors: List[str] = []
        for attempt in range(self.transient_error_retries + 1):
            self._retry_allowed = attempt < self.transient_error_retries
            try:
                run = self._attempt(scenario)
            except _TransientError as exc:
                errors.append(str(exc))
                delay = self.transient_error_backoff_s * (2 ** attempt)
                logger.warning(
                    "Scenario %s: MILO answered with an error reply (%s). Waiting %.0f s, "
                    "then running it again from scratch (retry %d/%d).",
                    scenario.id, exc, delay, attempt + 1, self.transient_error_retries)
                self._sleep(delay)
                continue
            run.started_at = started
            run.duration_s = round(time.perf_counter() - start, 3)
            run.transient_retries = len(errors)
            run.transient_errors = errors
            return run
        raise AssertionError("unreachable: the last attempt never raises _TransientError")

    def _attempt(self, scenario: Scenario) -> ScenarioRun:
        started = _now()
        start = time.perf_counter()
        records: List[ConversationRecord] = []
        status, error = "completed", None

        try:
            for index, plan in enumerate(scenario.conversations):
                user = self.users.user(scenario.id, plan.user)
                record = ConversationRecord(
                    index=index,
                    user_alias=plan.user,
                    user_id=user.user_id,
                    sender_id=self.users.new_sender_id(user),
                    note=plan.note,
                )
                records.append(record)
                earlier = [r for r in records[:-1] if r.user_alias == plan.user]
                self._run_conversation(scenario, plan, record, earlier)
        except _StopScenario as stop:
            status, error = stop.status, stop.error
            logger.warning("Scenario %s stopped: %s", scenario.id, stop.error)

        return ScenarioRun(
            scenario_id=scenario.id,
            status=status,  # type: ignore[arg-type]
            conversations=records,
            started_at=started,
            finished_at=_now(),
            duration_s=round(time.perf_counter() - start, 3),
            error=error,
        )

    def _run_conversation(
        self,
        scenario: Scenario,
        plan: ConversationPlan,
        record: ConversationRecord,
        earlier: List[ConversationRecord],
    ) -> None:
        for text in plan.messages:
            self._exchange(record, text)

        turns = min(plan.simulate_turns, self.max_simulated_turns)
        for _ in range(turns):
            if self.student is None:
                raise _StopScenario(
                    "simulator_failure",
                    "Scenario needs a simulated student, but no Gemini simulator is configured.",
                )
            try:
                turn = self.student.next_turn(scenario, plan, record.messages, earlier)
            except GeminiError as exc:
                raise _StopScenario("simulator_failure", str(exc)) from exc

            if turn.done:
                record.ended_by_student = True
                break

            text, title = self._resolve_button(record, turn)
            if not text:
                record.ended_by_student = True
                break
            record.simulated_turns += 1
            self._exchange(record, text, button_title=title)

    @staticmethod
    def _resolve_button(record: ConversationRecord, turn: StudentTurn):
        if turn.button:
            last_milo = [m for m in record.messages if m.role == "milo"]
            for message in reversed(last_milo):
                for button in message.buttons:
                    if button.get("title", "").strip().lower() == turn.button.strip().lower():
                        payload = button.get("payload") or button.get("title")
                        return payload, button.get("title")
                if message.buttons:
                    break
        return turn.message.strip(), None

    def _exchange(self, record: ConversationRecord, text: str,
                  button_title: Optional[str] = None) -> None:
        turn = record.student_turns
        if turn and self.between_turns_delay_s:
            self._sleep(self.between_turns_delay_s)

        record.messages.append(
            Message(role="student", text=text, button_title=button_title, turn=turn)
        )

        try:
            reply = self.milo.send(record.sender_id, text)
        except MiloError as exc:
            record.requests.append(RequestRecord(
                turn=turn, latency_s=round(exc.latency_s, 3), ok=False,
                status_code=exc.status_code, attempts=exc.attempts,
                failure=exc.kind, error=str(exc),  # type: ignore[arg-type]
            ))
            status = "infrastructure_failure" if exc.kind == "infrastructure" else "milo_failure"
            raise _StopScenario(status, str(exc)) from exc

        texts = reply.texts
        record.requests.append(RequestRecord(
            turn=turn, latency_s=round(reply.latency_s, 3), ok=True,
            status_code=reply.status_code, attempts=reply.attempts,
            empty_reply=not texts,
        ))
        blocked = next((t for t in texts if any(p.search(t) for p in self._transient)), None)
        where = f"conversation {record.index + 1}, turn {turn + 1}: \"{(blocked or '')[:60]}\""
        if blocked and self._retry_allowed:
            raise _TransientError(where)
        for item in reply.messages:
            body = item.get("text") or ""
            if not body and not item.get("buttons"):
                continue
            record.messages.append(Message(
                role="milo",
                text=body,
                buttons=item.get("buttons") or [],
                turn=turn,
                fallback=any(p.search(body) for p in self._fallback),
            ))
        if blocked:
            # Says nothing about MILO's behaviour, so it is not judged.
            raise _StopScenario("milo_failure", f"MILO kept answering with an error reply ({where})")
