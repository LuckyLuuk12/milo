"""Benchmark orchestration with checkpointing and resume.

Layout of a run directory (results/<run_id>/):
    manifest.json          run metadata (dataset, models, commit, settings)
    scenarios.json         snapshot of the exact scenarios in this run
    conversations/<id>.json  saved as soon as a scenario's conversations end
    evaluations/<id>.json    saved as soon as a scenario is judged
    results.json, report.md  regenerated at the end of every (resumed) run

Resume rules:
- Conversations that completed (or where MILO itself failed) are kept.
  Infrastructure and simulator (Gemini) failures are run again.
- Evaluations that completed are kept; partial or failed judge runs are
  re-judged using the saved transcript, without calling MILO again.
"""

from __future__ import annotations

import json
import logging
import random
import re
import subprocess
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from pydantic import BaseModel

from .config import REPO_DIR, Settings
from .judge.evaluator import Evaluator
from .llm.gemini import UsageTracker
from .models.conversation import ScenarioRun
from .models.result import RunManifest, ScenarioEvaluation
from .models.scenario import Dataset, Scenario
from .simulator.conversation_simulator import ConversationSimulator
from .simulator.milo_client import MiloClient
from .simulator.user_manager import UserManager

logger = logging.getLogger(__name__)

RERUN_STATUSES = {"infrastructure_failure", "simulator_failure"}
REJUDGE_STATUSES = {"partial", "evaluation_failure"}
# Most informative first, so an interrupted or rate-limited run still covers it.
TYPE_ORDER = ["multi_turn", "multi_conversation", "single_turn"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: Path, data) -> None:
    """Atomic write, so an interrupted run never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, BaseModel):
        text = data.model_dump_json(indent=2)
    else:
        text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def git_commit() -> Optional[str]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_DIR,
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO_DIR,
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        return f"{commit}{'-dirty' if dirty else ''}"
    except (OSError, subprocess.SubprocessError):
        return None


def model_label(settings: Settings, role: str) -> str:
    role_settings = getattr(settings.llm, role)
    return f"{role_settings.provider}:{role_settings.model}"


def select_scenarios(
    dataset: Dataset,
    *,
    count: Optional[int] = None,
    category: Optional[str] = None,
    scenario_type: Optional[str] = None,
    ids: Optional[List[str]] = None,
    seed: int = 42,
) -> List[Scenario]:
    """Filter, then (with count) take a reproducible sample that spreads
    over categories round-robin."""
    scenarios = list(dataset.scenarios)
    if ids:
        wanted = set(ids)
        missing = wanted - {s.id for s in scenarios}
        if missing:
            raise ValueError(f"Unknown scenario id(s): {', '.join(sorted(missing))}")
        scenarios = [s for s in scenarios if s.id in wanted]
    if category:
        scenarios = [s for s in scenarios if s.category == category]
    if scenario_type:
        scenarios = [s for s in scenarios if s.type == scenario_type]
    if not count or count >= len(scenarios):
        return scenarios

    rng = random.Random(seed)
    by_category: Dict[str, List[Scenario]] = defaultdict(list)
    for scenario in scenarios:
        by_category[scenario.category].append(scenario)
    for bucket in by_category.values():
        rng.shuffle(bucket)

    picked: List[Scenario] = []
    while len(picked) < count:
        for name in sorted(by_category):
            if by_category[name] and len(picked) < count:
                picked.append(by_category[name].pop(0))
    order = {s.id: i for i, s in enumerate(dataset.scenarios)}
    return sorted(picked, key=lambda s: order[s.id])


class RunStore:
    def __init__(self, root: Path):
        self.root = root

    @property
    def manifest_path(self) -> Path:
        return self.root / "manifest.json"

    def conversation_path(self, scenario_id: str) -> Path:
        return self.root / "conversations" / f"{scenario_id}.json"

    def evaluation_path(self, scenario_id: str) -> Path:
        return self.root / "evaluations" / f"{scenario_id}.json"

    def load_manifest(self) -> RunManifest:
        return RunManifest.model_validate_json(self.manifest_path.read_text(encoding="utf-8"))

    def save_manifest(self, manifest: RunManifest) -> None:
        write_json(self.manifest_path, manifest)

    def load_scenarios(self) -> List[Scenario]:
        data = json.loads((self.root / "scenarios.json").read_text(encoding="utf-8"))
        return sorted((Scenario.model_validate(s) for s in data),
                      key=lambda s: TYPE_ORDER.index(s.type))

    def save_scenarios(self, scenarios: List[Scenario]) -> None:
        write_json(self.root / "scenarios.json",
                   [s.model_dump(mode="json") for s in scenarios])

    def load_run(self, scenario_id: str) -> Optional[ScenarioRun]:
        path = self.conversation_path(scenario_id)
        if not path.exists():
            return None
        return ScenarioRun.model_validate_json(path.read_text(encoding="utf-8"))

    def load_evaluation(self, scenario_id: str) -> Optional[ScenarioEvaluation]:
        path = self.evaluation_path(scenario_id)
        if not path.exists():
            return None
        return ScenarioEvaluation.model_validate_json(path.read_text(encoding="utf-8"))


def got_no_answer(run: ScenarioRun, error_patterns: List[str]) -> bool:
    """MILO failed or sent an error reply instead of an answer (also in runs
    from before such scenarios were marked as failed)."""
    return run.status != "completed" or any(
        re.search(p, m.text, re.IGNORECASE)
        for c in run.conversations for m in c.messages if m.role == "milo"
        for p in error_patterns
    )


def new_run_id(dataset_id: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = "".join(c if c.isalnum() else "-" for c in dataset_id.lower())[:24].strip("-")
    return f"{stamp}-{slug}-{uuid.uuid4().hex[:4]}"


def create_run(
    settings: Settings,
    dataset: Dataset,
    dataset_path: Path,
    scenarios: List[Scenario],
    *,
    mode: str,
    judge_enabled: bool,
) -> RunStore:
    run_id = new_run_id(dataset.id)
    store = RunStore(settings.path(settings.results_dir) / run_id)
    store.save_scenarios(scenarios)
    store.save_manifest(RunManifest(
        run_id=run_id,
        created_at=_now(),
        mode=mode,  # type: ignore[arg-type]
        dataset_id=dataset.id,
        dataset_version=dataset.version,
        dataset_path=str(dataset_path),
        scenario_ids=[s.id for s in scenarios],
        milo_commit=git_commit(),
        milo_base_url=settings.milo.base_url,
        judge_model=model_label(settings, "judge") if judge_enabled else "disabled",
        simulator_model=model_label(settings, "simulator"),
        generator_model=dataset.generated_by if dataset.generated_by != "manual" else None,
        settings=settings.public_dict(),
        judge_enabled=judge_enabled,
    ))
    return store


class AbortRun(Exception):
    """MILO is unreachable: stop early instead of failing every scenario."""


class Benchmark:
    def __init__(
        self,
        settings: Settings,
        *,
        milo: MiloClient,
        simulator_factory: Callable[[UserManager], ConversationSimulator],
        evaluator: Evaluator,
        usage: UsageTracker,
    ):
        self.settings = settings
        self.milo = milo
        self.simulator_factory = simulator_factory
        self.evaluator = evaluator
        self.usage = usage

    def execute(
        self,
        store: RunStore,
        *,
        retry_failed: bool = False,
        on_scenario: Callable[[Scenario, ScenarioRun, ScenarioEvaluation], None] = lambda *a: None,
        on_stage: Callable[[str, Scenario], None] = lambda *a: None,
    ) -> RunManifest:
        manifest = store.load_manifest()
        scenarios = store.load_scenarios()
        users = UserManager(prefix=self.settings.milo.test_user_prefix, run_id=manifest.run_id)
        simulator = self.simulator_factory(users)
        start = time.perf_counter()

        needs_milo = any(self._needs_conversation(store, s, retry_failed) for s in scenarios)
        if needs_milo and not self.milo.health():
            raise AbortRun(
                f"MILO is not reachable at {self.settings.milo.base_url} "
                f"({self.settings.milo.api_mode} mode). Start it (./run.sh) and retry."
            )

        try:
            for scenario in scenarios:
                on_stage("conversation", scenario)
                run = self._conversation(store, simulator, scenario, retry_failed)
                if run.status == "infrastructure_failure":
                    raise AbortRun(
                        f"Lost connection to MILO during {scenario.id}: {run.error}"
                    )
                on_stage("judge", scenario)
                evaluation = self._evaluation(store, scenario, run)
                on_scenario(scenario, run, evaluation)
        finally:
            self._close(manifest, store, start)
        return manifest

    @staticmethod
    def to_judge(store: RunStore, force: bool) -> List[Scenario]:
        def needed(scenario: Scenario) -> bool:
            run, existing = store.load_run(scenario.id), store.load_evaluation(scenario.id)
            if run is None or run.status != "completed":
                return False
            return (force or existing is None or existing.judge is None
                    or existing.status in REJUDGE_STATUSES)

        return [s for s in store.load_scenarios() if needed(s)]

    def judge(
        self,
        store: RunStore,
        *,
        force: bool = False,
        on_scenario: Callable[[Scenario, ScenarioRun, ScenarioEvaluation], None] = lambda *a: None,
        on_stage: Callable[[str, Scenario], None] = lambda *a: None,
    ) -> RunManifest:
        """Judge saved transcripts without contacting MILO.

        By default only scenarios that have no LLM judgement yet (run with
        --no-judge, or the judge failed) are judged; force re-judges all.
        """
        manifest = store.load_manifest()
        start = time.perf_counter()
        manifest.judge_enabled = True
        manifest.judge_model = model_label(self.settings, "judge")
        try:
            for scenario in self.to_judge(store, force):
                run = store.load_run(scenario.id)
                on_stage("judge", scenario)
                evaluation = self.evaluator.evaluate(scenario, run)
                write_json(store.evaluation_path(scenario.id), evaluation)
                on_scenario(scenario, run, evaluation)
        finally:
            self._close(manifest, store, start)
        return manifest

    def _close(self, manifest: RunManifest, store: RunStore, start: float) -> None:
        manifest.total_duration_s = round(
            manifest.total_duration_s + time.perf_counter() - start, 3
        )
        for role, numbers in self.usage.as_dict().items():
            total = manifest.gemini_usage.setdefault(role, {})
            for key, value in numbers.items():
                total[key] = total.get(key, 0) + value
        manifest.finished_at = _now()
        store.save_manifest(manifest)

    def _needs_conversation(self, store: RunStore, scenario: Scenario, retry_failed: bool) -> bool:
        run = store.load_run(scenario.id)
        if run is None or run.status in RERUN_STATUSES:
            return True
        return retry_failed and got_no_answer(run, self.settings.milo.transient_error_patterns)

    def _conversation(self, store, simulator, scenario, retry_failed) -> ScenarioRun:
        if not self._needs_conversation(store, scenario, retry_failed):
            return store.load_run(scenario.id)  # type: ignore[return-value]

        delay = self.settings.benchmark.between_scenarios_delay_s
        if getattr(self, "_ran_scenario", False) and delay:
            time.sleep(delay)
        self._ran_scenario = True
        logger.info("Running %s (%s)", scenario.id, scenario.type)
        run = simulator.run(scenario)
        write_json(store.conversation_path(scenario.id), run)
        # A new transcript invalidates any earlier evaluation.
        store.evaluation_path(scenario.id).unlink(missing_ok=True)
        return run

    def _evaluation(self, store, scenario, run) -> ScenarioEvaluation:
        existing = store.load_evaluation(scenario.id)
        if existing:
            unjudged = run.status == "completed" and existing.judge is None
            # Without a judge an undecided evaluation must stay undecided:
            # assertions alone would turn it into a pass.
            if not self.evaluator.judge_enabled or not (
                unjudged or existing.status in REJUDGE_STATUSES
            ):
                return existing
        evaluation = self.evaluator.evaluate(scenario, run)
        write_json(store.evaluation_path(scenario.id), evaluation)
        return evaluation
