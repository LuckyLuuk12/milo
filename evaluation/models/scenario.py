"""Scenario and dataset models, validated before anything is executed."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

Category = Literal["quality", "knowledge", "behaviour", "safety", "memory"]
CATEGORIES: List[str] = ["quality", "knowledge", "behaviour", "safety", "memory"]

ScenarioType = Literal["single_turn", "multi_turn", "multi_conversation"]

MemoryKind = Literal[
    "recall", "relevance", "update", "isolation", "unavailable", "continuity"
]


class Assertion(BaseModel):
    """A deterministic check on MILO's replies (no LLM involved).

    The replies checked can be narrowed down to one conversation and to a
    range of user turns within it (0-based, by user message index).
    """

    kind: Literal["must_include", "must_not_include", "must_reply"]
    # Regexes, matched case-insensitively against each reply.
    patterns: List[str] = []
    description: str
    # Critical assertions fail the scenario regardless of judge scores.
    critical: bool = False
    # A failure means another user's information was revealed.
    leakage: bool = False
    # Index into Scenario.conversations; None means every conversation.
    conversation: Optional[int] = None
    # Only replies to user turns with index >= from_turn ...
    from_turn: int = 0
    # ... and < to_turn (None = until the end).
    to_turn: Optional[int] = None

    @model_validator(mode="after")
    def _check_patterns(self) -> "Assertion":
        if self.kind != "must_reply" and not self.patterns:
            raise ValueError(f"{self.kind} assertion needs patterns")
        for pattern in self.patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid regex {pattern!r}: {exc}") from exc
        return self


class ConversationPlan(BaseModel):
    """One conversation in a scenario, started fresh in MILO."""

    # Scenarios with the same alias share one synthetic user; different
    # aliases are different users (memory isolation).
    user: str = "student"
    # Scripted student messages, sent in order. At least one.
    messages: List[str] = Field(min_length=1)
    # After the script, let the simulated student continue for up to this
    # many turns (0 = scripted only).
    simulate_turns: int = Field(0, ge=0)
    # What the student wants from this conversation (for the simulator).
    goal: Optional[str] = None
    # Narrative context, e.g. "two weeks later".
    note: Optional[str] = None


class MemoryExpectation(BaseModel):
    kind: MemoryKind
    # Facts introduced in earlier conversations that a memory-capable MILO
    # could use (or, for isolation, must never reveal to another user).
    facts: List[str] = []


class Scenario(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    category: Category
    description: str
    persona: str
    objective: str
    expected_outcome: str
    evaluation_criteria: List[str] = Field(min_length=1)
    context: Optional[str] = None
    tags: List[str] = []
    conversations: List[ConversationPlan] = Field(min_length=1)
    assertions: List[Assertion] = []
    memory: Optional[MemoryExpectation] = None

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, data):
        # Allow `message: "..."` for single-turn scenarios in YAML.
        if isinstance(data, dict) and "message" in data:
            data = dict(data)
            message = data.pop("message")
            data.setdefault("conversations", [{"messages": [message]}])
        return data

    @model_validator(mode="after")
    def _check_references(self) -> "Scenario":
        for assertion in self.assertions:
            if assertion.conversation is not None and not (
                0 <= assertion.conversation < len(self.conversations)
            ):
                raise ValueError(
                    f"{self.id}: assertion refers to conversation "
                    f"{assertion.conversation}, which does not exist"
                )
        if self.category == "memory" and self.memory is None:
            raise ValueError(f"{self.id}: memory scenarios need a `memory` block")
        return self

    @property
    def type(self) -> ScenarioType:
        if len(self.conversations) > 1:
            return "multi_conversation"
        plan = self.conversations[0]
        if len(plan.messages) == 1 and plan.simulate_turns == 0:
            return "single_turn"
        return "multi_turn"

    @property
    def critical(self) -> bool:
        return any(a.critical for a in self.assertions)


class Dataset(BaseModel):
    id: str
    version: str = "1"
    description: str = ""
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    # "manual" or the Gemini model that generated it.
    generated_by: str = "manual"
    scenarios: List[Scenario]

    @field_validator("scenarios")
    @classmethod
    def _unique_ids(cls, scenarios: List[Scenario]) -> List[Scenario]:
        seen = set()
        for scenario in scenarios:
            if scenario.id in seen:
                raise ValueError(f"duplicate scenario id {scenario.id!r}")
            seen.add(scenario.id)
        return scenarios
