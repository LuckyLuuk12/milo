"""Command-line interface: python -m evaluation <command> --help"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import List, Optional

from .config import Settings, load_settings, load_specification
from .models.scenario import CATEGORIES

log = logging.getLogger("evaluation")


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def _llm(settings: Settings, role: str, usage):
    """The LLM client for a role, per its configured provider."""
    role_settings = getattr(settings.llm, role)
    if role_settings.provider == "claude_code":
        from .llm.claude_code import ClaudeCodeClient

        return ClaudeCodeClient(
            settings=role_settings,
            retry=settings.llm.retry,
            timeout_s=settings.llm.claude_code.timeout_s,
            role=role,
            command=settings.llm.claude_code.command,
            usage=usage,
        )
    from .llm.gemini import GeminiClient

    return GeminiClient(
        api_key=settings.gemini_api_key,
        settings=role_settings,
        retry=settings.llm.retry,
        timeout_s=settings.llm.timeout_s,
        role=role,
        usage=usage,
    )


def _label(settings: Settings, role: str) -> str:
    from .runner import model_label

    return model_label(settings, role)


def _require_credentials(settings: Settings, roles: List[str], hint: str = "") -> None:
    """Gemini roles need GEMINI_API_KEY; Claude Code roles use the CLI's login."""
    missing = [r for r in roles
               if getattr(settings.llm, r).provider == "gemini" and not settings.gemini_api_key]
    if missing:
        raise SystemExit(f"GEMINI_API_KEY is not set (needed for: {', '.join(missing)}). "
                         f"Set it in the repository-root .env{hint}.")


def _check_models(settings: Settings, roles: List[str], allow_busy: bool = True) -> None:
    """Fail fast on a wrong model name, key or login, before anything runs.

    A model that is only busy (429/5xx after all retries, or a usage limit)
    does not stop a run when allow_busy: conversations are still saved, and
    judgements that fail can be done later with `judge --run-id ...`."""
    from .llm.gemini import LLMError, UsageTracker

    checked = set()
    for role in roles:
        label = _label(settings, role)
        if label in checked:
            continue
        checked.add(label)
        try:
            _llm(settings, role, UsageTracker()).check_model()
        except LLMError as exc:
            if exc.retryable and allow_busy:
                print(f"WARNING: {role} model {label} is not available right now ({exc}). "
                      "Continuing: failed judgements stay undecided and can be redone "
                      "later with `python -m evaluation judge --run-id <run-id>`.",
                      file=sys.stderr)
                continue
            raise SystemExit(f"Model check failed: {exc}")


def _benchmark(settings: Settings, judge_enabled: bool):
    from .judge.evaluator import Evaluator
    from .llm.gemini import UsageTracker
    from .runner import Benchmark
    from .simulator.conversation_simulator import ConversationSimulator, StudentSimulator
    from .simulator.milo_client import MiloClient

    usage = UsageTracker()
    spec = load_specification(settings)

    student = None
    if settings.llm.simulator.provider != "gemini" or settings.gemini_api_key:
        student = StudentSimulator(_llm(settings, "simulator", usage))
    else:
        log.warning("GEMINI_API_KEY not set: scripted turns only, simulated turns will fail.")

    judge = _llm(settings, "judge", usage) if judge_enabled else None
    milo = MiloClient(settings.milo)

    def simulator_factory(users):
        return ConversationSimulator(
            milo, users, student,
            max_simulated_turns=settings.benchmark.max_simulated_turns,
            fallback_patterns=settings.milo.fallback_patterns,
            between_turns_delay_s=settings.benchmark.between_turns_delay_s,
            transient_error_patterns=settings.milo.transient_error_patterns,
            transient_error_retries=settings.milo.transient_error_retries,
            transient_error_backoff_s=settings.milo.transient_error_backoff_s,
        )

    evaluator = Evaluator(spec, judge_client=judge,
                          pass_threshold=settings.benchmark.pass_threshold)
    return Benchmark(settings, milo=milo, simulator_factory=simulator_factory,
                     evaluator=evaluator, usage=usage)


class _Progress:
    """Two progress bars (conversations, judging) below one result line per
    scenario. Without a terminal only the result lines are printed."""

    RESULTS = {True: ("pass", "green"), False: ("fail", "red"), None: ("undecided", "yellow")}

    def __init__(self, total: int, *, conversations: bool, judging: bool):
        from rich.progress import (
            BarColumn, MofNCompleteColumn, Progress, TextColumn, TimeElapsedColumn,
        )

        self.bars = Progress(
            TextColumn("{task.description:<13}"), BarColumn(), MofNCompleteColumn(),
            TimeElapsedColumn(), TextColumn("[dim]{task.fields[now]}"), console=_console(),
        )
        self.total, self.done = total, 0
        self.tasks = {}
        if conversations:
            self.tasks["conversation"] = self.bars.add_task("Conversations", total=total, now="")
        if judging:
            self.tasks["judge"] = self.bars.add_task("Judging", total=total, now="")

    def __enter__(self):
        self.bars.start()
        return self

    def __exit__(self, *exc):
        self.bars.stop()

    def _update(self, stage: str, **kwargs) -> None:
        if stage in self.tasks:
            self.bars.update(self.tasks[stage], **kwargs)

    def stage(self, stage: str, scenario) -> None:
        self._update(stage, now=scenario.id)
        if stage == "judge":
            self._update("conversation", advance=1, now="")

    def scenario(self, scenario, run, evaluation) -> None:
        self.done += 1
        self._update("judge", advance=1, now="")
        if run.status != "completed":
            result, style = f"not judged: {run.status}", "yellow"
        elif evaluation.critical_failure:
            result, style = "CRITICAL FAIL", "bold red"
        else:
            result, style = self.RESULTS[evaluation.passed]
        score = f"{evaluation.overall_score:.2f}" if evaluation.overall_score is not None else "-"
        self.bars.console.print(
            f"{self.done:>3}/{self.total} {scenario.id:<36} {score:>5}  [{style}]{result}[/]",
            highlight=False, soft_wrap=True)


_CONSOLE = None


def _console():
    """One shared console, so log lines don't break the progress bars."""
    global _CONSOLE
    if _CONSOLE is None:
        from rich.console import Console

        _CONSOLE = Console()
    return _CONSOLE


def _finish(settings: Settings, store) -> int:
    from .reporting.exporters import export_run

    json_path, md_path, summary = export_run(
        store, latency_target_p95_s=settings.benchmark.latency_target_p95_s
    )
    o = summary["overall"]
    print()
    print(f"Run {summary['run_id']}: {o['executed']}/{o['total_scenarios']} executed, "
          f"pass rate {o['pass_rate'] if o['pass_rate'] is not None else '-'}, "
          f"score {o['overall_score'] if o['overall_score'] is not None else '-'}, "
          f"critical failures {o['critical_failures']}")
    print(f"Report:  {md_path.with_suffix('.html')}  (open in a browser)")
    print(f"         {md_path}")
    print(f"Results: {json_path}")
    from .runner import got_no_answer

    manifest = store.load_manifest()
    runs = [store.load_run(i) for i in manifest.scenario_ids]
    blocked = sum(1 for r in runs if r and got_no_answer(r, settings.milo.transient_error_patterns))
    if blocked:
        print(f"\n{blocked} scenario(s) got an error or no answer from MILO (e.g. rate limit). "
              f"Run only those again:\n"
              f"  python -m evaluation resume --run-id {summary['run_id']} --retry-failed")
    # Without a judge, scenarios that have no assertions are always undecided.
    finished = (o["passed"] + o["failed"] if manifest.judge_enabled
                else o["completed_conversations"])
    incomplete = o["total_scenarios"] - finished
    if incomplete:
        print(f"\n{incomplete} scenario(s) have no result, so this run does not count as successful.")
    return 1 if o["critical_failures"] or incomplete else 0


def _execute(settings: Settings, store, *, judge: bool, retry_failed: bool = False) -> int:
    from .runner import AbortRun

    manifest = store.load_manifest()
    print(f"Run {manifest.run_id}: {len(manifest.scenario_ids)} scenarios "
          f"(dataset {manifest.dataset_id} v{manifest.dataset_version})")
    benchmark = _benchmark(settings, judge)
    try:
        with _Progress(len(manifest.scenario_ids), conversations=True, judging=judge) as progress:
            benchmark.execute(store, retry_failed=retry_failed,
                              on_scenario=progress.scenario, on_stage=progress.stage)
    except AbortRun as exc:
        print(f"\nStopped: {exc}", file=sys.stderr)
        print(f"Resume with: python -m evaluation resume --run-id {manifest.run_id}",
              file=sys.stderr)
        _finish(settings, store)
        return 2
    except KeyboardInterrupt:
        print(f"\nInterrupted. Resume with: python -m evaluation resume --run-id "
              f"{manifest.run_id}", file=sys.stderr)
        _finish(settings, store)
        return 130
    return _finish(settings, store)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_generate(args, settings: Settings) -> int:
    from .generator.scenario_generator import ScenarioGenerator
    from .llm.gemini import UsageTracker

    _check_models(settings, ["generator"])
    count = args.count or settings.generator.default_count
    categories = [args.category] if args.category else None
    stamp_id = args.name
    output = Path(args.output) if args.output else None
    generator = ScenarioGenerator(
        _llm(settings, "generator", UsageTracker()),
        load_specification(settings),
        batch_size=settings.generator.batch_size,
        type_mix={args.type: 1.0} if args.type else settings.generator.type_mix,
    )
    if output is None:
        from datetime import datetime, timezone
        stamp_id = stamp_id or f"gen-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"
        output = settings.path(settings.generator.output_dir) / f"{stamp_id}.yaml"

    dataset = generator.generate(
        count, output, categories=categories, dataset_id=stamp_id,
        on_progress=lambda done, total: print(f"generated {done}/{total}", flush=True),
    )
    print(f"Saved {len(dataset.scenarios)} scenarios to {output}")
    return 0


def _resolve_dataset(settings: Settings, value: Optional[str]) -> Path:
    path = Path(value) if value else settings.path(settings.benchmark.dataset)
    if not path.is_absolute() and not path.exists():
        path = settings.path(str(path))
    if not path.exists():
        raise SystemExit(f"Dataset not found: {path}")
    return path


def cmd_run(args, settings: Settings) -> int:
    from .generator.scenario_generator import load_dataset
    from .runner import create_run, select_scenarios

    judge = not args.no_judge
    if judge:
        _require_credentials(settings, ["judge"], ", or use --no-judge")

    _check_models(settings, ["simulator", "judge"] if judge else ["simulator"])
    if args.exploratory:
        rc = cmd_generate(argparse.Namespace(
            count=args.count or settings.generator.default_count,
            category=args.category, type=args.type, name=None, output=None), settings)
        if rc:
            return rc
        generated = sorted(settings.path(settings.generator.output_dir).glob("gen-*.yaml"),
                           key=lambda p: p.stat().st_mtime)
        dataset_path = generated[-1]
        mode, count = "exploratory", None
    else:
        dataset_path = _resolve_dataset(settings, args.dataset)
        mode, count = "standard", None if args.all else args.count

    dataset = load_dataset(dataset_path)
    scenarios = select_scenarios(
        dataset, count=count, category=None if args.exploratory else args.category,
        scenario_type=args.type, ids=args.scenario, seed=settings.benchmark.seed,
    )
    if not scenarios:
        raise SystemExit("No scenarios match the given filters.")

    store = create_run(settings, dataset, dataset_path, scenarios, mode=mode,
                       judge_enabled=judge)
    return _execute(settings, store, judge=judge)


def _store(settings: Settings, run_id: str):
    from .runner import RunStore

    store = RunStore(settings.path(settings.results_dir) / run_id)
    if not store.manifest_path.exists():
        raise SystemExit(f"No run {run_id!r} in {store.root.parent}")
    return store


def cmd_resume(args, settings: Settings) -> int:
    store = _store(settings, args.run_id)
    judge = store.load_manifest().judge_enabled and not args.no_judge
    if judge:
        _require_credentials(settings, ["judge"])
    _check_models(settings, ["simulator", "judge"] if judge else ["simulator"])
    return _execute(settings, store, judge=judge, retry_failed=args.retry_failed)


def cmd_judge(args, settings: Settings) -> int:
    _require_credentials(settings, ["judge"])
    store = _store(settings, args.run_id)
    _check_models(settings, ["judge"], allow_busy=False)
    manifest = store.load_manifest()
    print(f"Judging saved conversations of run {manifest.run_id} "
          f"with {_label(settings, 'judge')} (MILO is not contacted)")
    benchmark = _benchmark(settings, judge_enabled=True)
    try:
        total = len(benchmark.to_judge(store, args.all))
        with _Progress(total, conversations=False, judging=True) as progress:
            benchmark.judge(store, force=args.all,
                            on_scenario=progress.scenario, on_stage=progress.stage)
    except KeyboardInterrupt:
        print(f"\nInterrupted. Continue with: python -m evaluation judge --run-id "
              f"{manifest.run_id}", file=sys.stderr)
    return _finish(settings, store)


def cmd_report(args, settings: Settings) -> int:
    store = _store(settings, args.run_id)
    rc = _finish(settings, store)
    if args.print:
        print()
        print((store.root / "report.md").read_text(encoding="utf-8"))
    return rc


def cmd_list(args, settings: Settings) -> int:
    from .generator.scenario_generator import load_dataset
    from .runner import RunStore

    print("Datasets:")
    for folder in ("datasets/standard", settings.generator.output_dir):
        for path in sorted(settings.path(folder).glob("*.yaml")):
            try:
                dataset = load_dataset(path)
                types = {}
                for s in dataset.scenarios:
                    types[s.type] = types.get(s.type, 0) + 1
                print(f"  {path.relative_to(settings.path('.'))}: {dataset.id} "
                      f"v{dataset.version}, {len(dataset.scenarios)} scenarios {types}")
            except Exception as exc:
                print(f"  {path.name}: invalid ({exc})")

    print("\nRuns:")
    results = settings.path(settings.results_dir)
    for folder in sorted(p for p in results.iterdir() if p.is_dir()) if results.exists() else []:
        store = RunStore(folder)
        if store.manifest_path.exists():
            manifest = store.load_manifest()
            done = sum(1 for s in manifest.scenario_ids if store.evaluation_path(s).exists())
            print(f"  {manifest.run_id}: {manifest.mode}, {done}/{len(manifest.scenario_ids)} evaluated")
    return 0


def cmd_check(args, settings: Settings) -> int:
    from .simulator.milo_client import MiloClient

    ok = MiloClient(settings.milo).health()
    print(f"MILO ({settings.milo.api_mode}) at {settings.milo.base_url}: "
          f"{'reachable' if ok else 'NOT reachable'}")
    print(f"GEMINI_API_KEY: {'set' if settings.gemini_api_key else 'NOT set'}")
    from .llm.gemini import LLMError, UsageTracker

    models_ok = True
    for role in ("generator", "simulator", "judge"):
        label = _label(settings, role)
        if getattr(settings.llm, role).provider == "gemini" and not settings.gemini_api_key:
            models_ok = False
            print(f"{role}: {label} SKIPPED (no GEMINI_API_KEY)")
            continue
        try:
            _llm(settings, role, UsageTracker()).check_model()
            print(f"{role}: {label} OK")
        except LLMError as exc:
            models_ok = False
            print(f"{role}: {label} FAILED: {exc}")
    return 0 if ok and models_ok else 1


# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation",
        description="Automated LLM-based evaluation of MILO (scenario generation, "
                    "conversation simulation against the real API, LLM judging).",
    )
    parser.add_argument("--config", help="Path to a config.yaml (default: evaluation/config.yaml)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("generate", help="Generate a new scenario dataset with the generator LLM")
    p.add_argument("--count", type=int, help="Number of scenarios (default from config)")
    p.add_argument("--category", choices=CATEGORIES, help="Only this category")
    p.add_argument("--type", choices=["single_turn", "multi_turn", "multi_conversation"],
                   help="Only this scenario type (default: the generator.type_mix in config)")
    p.add_argument("--name", help="Dataset id / file name (default gen-<timestamp>)")
    p.add_argument("--output", help="Output YAML path")
    p.set_defaults(func=cmd_generate)

    p = sub.add_parser("run", help="Run a benchmark (standard dataset by default)")
    p.add_argument("--dataset", help="Dataset YAML (default: benchmark.dataset in config)")
    p.add_argument("--count", type=int,
                   help="Run a reproducible sample of N scenarios (with --exploratory: "
                        "number of scenarios to generate)")
    p.add_argument("--all", action="store_true", help="Run every scenario (default)")
    p.add_argument("--category", choices=CATEGORIES, help="Only this category")
    p.add_argument("--type", choices=["single_turn", "multi_turn", "multi_conversation"],
                   help="Only this scenario type")
    p.add_argument("--scenario", action="append", metavar="ID",
                   help="Run only this scenario id (repeatable)")
    p.add_argument("--exploratory", action="store_true",
                   help="Generate a new dataset first and run it")
    p.add_argument("--no-judge", action="store_true",
                   help="Skip LLM judging (deterministic assertions only); judge later with `judge`")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("resume", help="Resume an interrupted run")
    p.add_argument("--run-id", required=True)
    p.add_argument("--retry-failed", action="store_true",
                   help="Also re-run conversations where MILO itself failed")
    p.add_argument("--no-judge", action="store_true")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("judge", help="Judge a run's saved conversations (no MILO calls), "
                                     "e.g. after `run --no-judge` or when the judge LLM was busy")
    p.add_argument("--run-id", required=True)
    p.add_argument("--all", action="store_true",
                   help="Re-judge every scenario, not only the unjudged/failed ones")
    p.set_defaults(func=cmd_judge)

    p = sub.add_parser("report", help="(Re)generate and show a run's report")
    p.add_argument("--run-id", required=True)
    p.add_argument("--print", action="store_true", help="Print the Markdown report")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("list", help="List datasets and runs")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("check", help="Check MILO connectivity and every configured LLM")
    p.set_defaults(func=cmd_check)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    from rich.logging import RichHandler

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(message)s",
        handlers=[RichHandler(console=_console(), show_time=False, show_path=False)],
    )
    settings = load_settings(Path(args.config) if args.config else None)
    return args.func(args, settings)


if __name__ == "__main__":
    sys.exit(main())
