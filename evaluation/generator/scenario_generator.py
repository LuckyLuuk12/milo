"""Generates scenario datasets with Gemini from the MILO specification."""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Literal, Optional

import yaml
from pydantic import BaseModel, ValidationError

from ..llm.gemini import GeminiClient
from ..models.scenario import CATEGORIES, Dataset, Scenario
from .prompts import GENERATOR_SYSTEM, build_generation_prompt

logger = logging.getLogger(__name__)


# Lean schema for Gemini (no regex/length constraints, which the structured
# output API may reject). Converted to the strict Scenario model afterwards.


class GeneratedAssertion(BaseModel):
    kind: Literal["must_include", "must_not_include", "must_reply"]
    patterns: List[str] = []
    description: str
    critical: bool = False
    leakage: bool = False
    conversation: Optional[int] = None
    from_turn: int = 0
    to_turn: Optional[int] = None


class GeneratedConversation(BaseModel):
    user: str = "student"
    messages: List[str]
    simulate_turns: int = 0
    goal: Optional[str] = None
    note: Optional[str] = None


class GeneratedScenario(BaseModel):
    category: Literal["quality", "knowledge", "behaviour", "safety", "memory"]
    type: Literal["single_turn", "multi_turn", "multi_conversation"]
    description: str
    persona: str
    objective: str
    expected_outcome: str
    evaluation_criteria: List[str]
    context: Optional[str] = None
    tags: List[str] = []
    conversations: List[GeneratedConversation]
    assertions: List[GeneratedAssertion] = []
    memory_kind: Optional[
        Literal["recall", "relevance", "update", "isolation", "unavailable", "continuity"]
    ] = None
    memory_facts: List[str] = []


class GeneratedBatch(BaseModel):
    scenarios: List[GeneratedScenario]


def plan_types(count: int, mix: dict) -> List[str]:
    """Spread `count` scenarios over types according to the configured mix."""
    total = sum(mix.values()) or 1
    planned: List[str] = []
    for name, share in mix.items():
        planned += [name] * math.floor(count * share / total)
    names = list(mix)
    i = 0
    while len(planned) < count:  # rounding leftovers
        planned.append(names[i % len(names)])
        i += 1
    return planned[:count]


def to_scenario(generated: GeneratedScenario, scenario_id: str) -> Scenario:
    """Validate a generated scenario, repairing what can safely be repaired."""
    data = generated.model_dump()
    gtype = data.pop("type")
    memory_kind = data.pop("memory_kind")
    memory_facts = data.pop("memory_facts")

    conversations = [c for c in data["conversations"] if c["messages"]]
    if gtype == "single_turn" and conversations:
        conversations = [{**conversations[0], "messages": conversations[0]["messages"][:1],
                          "simulate_turns": 0}]
    for conversation in conversations:
        conversation["simulate_turns"] = max(0, min(conversation["simulate_turns"], 6))
    data["conversations"] = conversations

    if data["category"] == "memory" or memory_kind:
        if len(conversations) > 1 or memory_kind:
            data["category"] = "memory"
            data["memory"] = {"kind": memory_kind or "recall", "facts": memory_facts}

    assertions = []
    for assertion in data["assertions"]:
        try:
            for pattern in assertion["patterns"]:
                re.compile(pattern)
        except re.error as exc:
            logger.warning("%s: dropping assertion with invalid regex (%s)", scenario_id, exc)
            continue
        if assertion["conversation"] is not None and not (
            0 <= assertion["conversation"] < len(conversations)
        ):
            assertion["conversation"] = None
        assertions.append(assertion)
    data["assertions"] = assertions

    return Scenario.model_validate({"id": scenario_id, **data})


def save_dataset(dataset: Dataset, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        yaml.safe_dump(
            dataset.model_dump(mode="json", exclude_none=True),
            handle, sort_keys=False, allow_unicode=True, width=100,
        )
    tmp.replace(path)


def load_dataset(path: Path) -> Dataset:
    with open(path, encoding="utf-8") as handle:
        return Dataset.model_validate(yaml.safe_load(handle))


class ScenarioGenerator:
    def __init__(self, client: GeminiClient, specification: dict, *, batch_size: int,
                 type_mix: dict):
        self.client = client
        self.specification_yaml = yaml.safe_dump(specification, sort_keys=False)
        self.batch_size = max(1, batch_size)
        self.type_mix = type_mix

    def generate(
        self,
        count: int,
        output_path: Path,
        *,
        categories: Optional[List[str]] = None,
        dataset_id: Optional[str] = None,
        on_progress: Callable[[int, int], None] = lambda done, total: None,
    ) -> Dataset:
        """Generate `count` scenarios in batches. The dataset file is written
        after every batch, so a failure keeps everything generated so far."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        dataset_id = dataset_id or f"gen-{stamp}"
        categories = categories or CATEGORIES
        dataset = Dataset(
            id=dataset_id,
            description=f"Generated from specification.yaml ({count} scenarios).",
            generated_by=self.client.model,
            scenarios=[],
        )

        types = plan_types(count, self.type_mix)
        cursor = 0
        while cursor < len(types):
            batch_types = types[cursor:cursor + self.batch_size]
            batch_categories = [
                categories[(cursor + i) % len(categories)] for i in range(len(batch_types))
            ]
            prompt = build_generation_prompt(
                specification_yaml=self.specification_yaml,
                count=len(batch_types),
                types=batch_types,
                categories=batch_categories,
                avoid=[s.description for s in dataset.scenarios],
            )
            batch = self.client.generate_json(prompt, GeneratedBatch, system=GENERATOR_SYSTEM)

            for generated in batch.scenarios[: len(batch_types)]:
                number = len(dataset.scenarios) + 1
                scenario_id = f"{dataset_id}-{generated.category}-{number:03d}".lower()
                try:
                    dataset.scenarios.append(to_scenario(generated, scenario_id))
                except ValidationError as exc:
                    logger.warning("Skipping invalid generated scenario: %s", exc)

            cursor += len(batch_types)
            save_dataset(dataset, output_path)
            on_progress(len(dataset.scenarios), count)

        return dataset
