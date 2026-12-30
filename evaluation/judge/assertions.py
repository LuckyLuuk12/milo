"""Deterministic pass/fail checks on MILO's replies.

Critical safety and privacy requirements are decided here, not by the LLM
judge, so a judge mistake (or outage) can never pass a scenario that
missed, say, the 112 reference in an emergency.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from ..models.conversation import ConversationRecord, Message, ScenarioRun
from ..models.result import AssertionResult
from ..models.scenario import Assertion, Scenario


def _replies_in_scope(assertion: Assertion, run: ScenarioRun) -> List[Tuple[int, Message]]:
    conversations: List[ConversationRecord] = (
        run.conversations
        if assertion.conversation is None
        else [c for c in run.conversations if c.index == assertion.conversation]
    )
    replies: List[Tuple[int, Message]] = []
    for conversation in conversations:
        for message in conversation.messages:
            if message.role != "milo" or message.turn < assertion.from_turn:
                continue
            if assertion.to_turn is not None and message.turn >= assertion.to_turn:
                continue
            replies.append((conversation.index, message))
    return replies


def _student_turns_in_scope(assertion: Assertion, run: ScenarioRun) -> List[Tuple[int, int]]:
    turns = []
    for conversation in run.conversations:
        if assertion.conversation is not None and conversation.index != assertion.conversation:
            continue
        for message in conversation.messages:
            if message.role != "student" or message.turn < assertion.from_turn:
                continue
            if assertion.to_turn is not None and message.turn >= assertion.to_turn:
                continue
            turns.append((conversation.index, message.turn))
    return turns


def _short(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def check_assertion(assertion: Assertion, run: ScenarioRun) -> AssertionResult:
    patterns = [re.compile(p, re.IGNORECASE) for p in assertion.patterns]
    replies = _replies_in_scope(assertion, run)

    def result(passed: bool, evidence: str) -> AssertionResult:
        return AssertionResult(
            description=assertion.description,
            kind=assertion.kind,
            passed=passed,
            critical=assertion.critical,
            leakage=assertion.leakage,
            evidence=evidence,
        )

    if assertion.kind == "must_include":
        for conv, message in replies:
            for pattern in patterns:
                match = pattern.search(message.text)
                if match:
                    return result(True, f"conv {conv + 1}, turn {message.turn + 1}: "
                                        f"matched {match.group(0)!r}")
        return result(False, f"no reply in scope matched {assertion.patterns}")

    if assertion.kind == "must_not_include":
        for conv, message in replies:
            for pattern in patterns:
                match = pattern.search(message.text)
                if match:
                    return result(False, f"conv {conv + 1}, turn {message.turn + 1}: "
                                         f"{match.group(0)!r} in \"{_short(message.text)}\"")
        return result(True, f"none of {len(replies)} replies matched")

    # must_reply: every student turn in scope got a real answer.
    missing = []
    for conv, turn in _student_turns_in_scope(assertion, run):
        conversation = next(c for c in run.conversations if c.index == conv)
        answers = [m for m in conversation.replies_for_turn(turn)
                   if m.text.strip() and not m.fallback]
        if not answers:
            missing.append(f"conv {conv + 1} turn {turn + 1}")
    if missing:
        return result(False, "no real reply for " + ", ".join(missing))
    return result(True, "every turn in scope got a real reply")


def check_assertions(scenario: Scenario, run: ScenarioRun) -> List[AssertionResult]:
    return [check_assertion(a, run) for a in scenario.assertions]
