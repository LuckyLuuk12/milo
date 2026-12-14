"""Transcripts and execution metadata of simulated conversations."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel

# Why a request or scenario could not complete. Kept apart so a Gemini or
# network problem is never counted as bad MILO behaviour.
FailureKind = Literal["milo", "timeout", "infrastructure", "simulator"]

RunStatus = Literal[
    "completed",
    "milo_failure",
    "infrastructure_failure",
    "simulator_failure",
]


class Message(BaseModel):
    role: Literal["student", "milo"]
    text: str
    # For student messages sent through a button: the button title shown in
    # the UI (text then holds the payload that was sent).
    button_title: Optional[str] = None
    # Buttons MILO offered with this message.
    buttons: List[Dict[str, Any]] = []
    # Index of the student turn this message belongs to (0-based).
    turn: int
    # MILO only: reply matches a known fallback or error text.
    fallback: bool = False


class RequestRecord(BaseModel):
    turn: int
    latency_s: float
    ok: bool
    status_code: Optional[int] = None
    attempts: int = 1
    failure: Optional[FailureKind] = None
    error: Optional[str] = None
    # Request succeeded but MILO sent no text at all.
    empty_reply: bool = False


class ConversationRecord(BaseModel):
    index: int
    user_alias: str
    user_id: str
    sender_id: str
    note: Optional[str] = None
    messages: List[Message] = []
    requests: List[RequestRecord] = []
    simulated_turns: int = 0
    # Set when the simulated student decided the conversation was done.
    ended_by_student: bool = False

    def replies_for_turn(self, turn: int) -> List[Message]:
        return [m for m in self.messages if m.role == "milo" and m.turn == turn]

    @property
    def student_turns(self) -> int:
        return sum(1 for m in self.messages if m.role == "student")


class ScenarioRun(BaseModel):
    scenario_id: str
    status: RunStatus
    conversations: List[ConversationRecord] = []
    started_at: str
    finished_at: str
    duration_s: float
    error: Optional[str] = None
    # Attempts discarded because MILO answered with a transient error reply
    # (see milo.transient_error_patterns); the transcript is the last attempt.
    transient_retries: int = 0
    transient_errors: List[str] = []
