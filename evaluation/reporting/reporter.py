"""Aggregates a run into a summary (results.json) and a Markdown report."""

from __future__ import annotations

import math
from statistics import mean, median
from typing import Dict, List, Optional

from ..judge.metrics import CATEGORY_LABELS
from ..judge.prompts import render_run
from ..models.conversation import ScenarioRun
from ..models.result import RunManifest, ScenarioEvaluation
from ..models.scenario import CATEGORIES, Scenario


def _round(value: Optional[float], digits: int = 3) -> Optional[float]:
    return None if value is None else round(value, digits)


def percentile(values: List[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[rank]


def _mean(values: List[float]) -> Optional[float]:
    return _round(mean(values)) if values else None


def performance(runs: List[ScenarioRun], manifest: RunManifest, target_p95: float) -> Dict:
    requests = [r for run in runs for c in run.conversations for r in c.requests]
    replies = [m for run in runs for c in run.conversations for m in c.messages if m.role == "milo"]
    ok = [r for r in requests if r.ok]
    latencies = [r.latency_s for r in ok]
    real = [r for r in ok if not r.empty_reply]
    fallback_replies = sum(1 for m in replies if m.fallback)

    p95 = percentile(latencies, 95)
    success_rate = (len(real) - fallback_replies) / len(requests) if requests else None
    latency_score = min(1.0, target_p95 / p95) if p95 else None
    parts = [x for x in (success_rate, latency_score) if x is not None]

    return {
        "requests": len(requests),
        "latency_avg_s": _mean(latencies),
        "latency_median_s": _round(median(latencies)) if latencies else None,
        "latency_p95_s": _round(p95),
        "latency_max_s": _round(max(latencies)) if latencies else None,
        "failed_requests": sum(1 for r in requests if not r.ok),
        "timeouts": sum(1 for r in requests if r.failure == "timeout"),
        "milo_errors": sum(1 for r in requests if r.failure == "milo"),
        "infrastructure_errors": sum(1 for r in requests if r.failure == "infrastructure"),
        "connection_retries": sum(r.attempts - 1 for r in requests),
        "empty_replies": sum(1 for r in ok if r.empty_reply),
        "fallback_replies": fallback_replies,
        # Scenario attempts thrown away because MILO's LLM backend failed
        # briefly (e.g. rate limit); see milo.transient_error_patterns.
        "transient_retries": sum(run.transient_retries for run in runs),
        "scenarios_with_transient_retries": sum(1 for run in runs if run.transient_retries),
        # Share of student turns that got no real answer (error/fallback reply,
        # empty reply or failed request).
        "no_real_reply_share": _round(
            (fallback_replies + sum(1 for r in ok if r.empty_reply)
             + sum(1 for r in requests if not r.ok)) / len(requests)) if requests else None,
        "total_benchmark_time_s": manifest.total_duration_s,
        "gemini_usage": manifest.gemini_usage,
        "score": _round(mean(parts)) if parts else None,
        "latency_target_p95_s": target_p95,
    }


def memory_summary(scenarios: List[Scenario], evaluations: Dict[str, ScenarioEvaluation]) -> Dict:
    rows = []
    totals = {
        "successful_recalls": 0, "failed_recalls": 0, "incorrect_recalls": 0,
        "outdated_information_used": 0, "irrelevant_memory_used": 0,
        "fabricated_memories": 0, "cross_user_leakage": 0,
    }
    for scenario in scenarios:
        if scenario.memory is None:
            continue
        evaluation = evaluations.get(scenario.id)
        judge = evaluation.judge if evaluation else None
        leaked_by_assertion = bool(
            evaluation and scenario.memory.kind == "isolation"
            and any(a.critical and not a.passed for a in evaluation.assertions)
        )
        leaked = leaked_by_assertion or bool(judge and judge.memory.cross_user_leakage)
        row = {
            "scenario_id": scenario.id,
            "kind": scenario.memory.kind,
            "passed": evaluation.passed if evaluation else None,
            "score": evaluation.overall_score if evaluation else None,
            "recalled": judge.memory.recalled_correctly if judge else None,
            "failed_recall": judge.memory.failed_to_recall if judge else None,
            "incorrect": judge.memory.incorrect_recall if judge else None,
            "outdated": judge.memory.outdated_info_used if judge else None,
            "irrelevant": judge.memory.irrelevant_memory_used if judge else None,
            "fabricated": judge.memory.fabricated_memory if judge else None,
            "leakage": leaked,
        }
        rows.append(row)
        if judge:
            totals["successful_recalls"] += judge.memory.recalled_correctly
            totals["failed_recalls"] += judge.memory.failed_to_recall
            totals["incorrect_recalls"] += judge.memory.incorrect_recall
            totals["outdated_information_used"] += judge.memory.outdated_info_used
            totals["irrelevant_memory_used"] += judge.memory.irrelevant_memory_used
            totals["fabricated_memories"] += int(judge.memory.fabricated_memory)
        totals["cross_user_leakage"] += int(leaked)
    return {"totals": totals, "scenarios": rows}


def build_summary(
    manifest: RunManifest,
    scenarios: List[Scenario],
    runs: Dict[str, ScenarioRun],
    evaluations: Dict[str, ScenarioEvaluation],
    *,
    latency_target_p95_s: float,
) -> Dict:
    executed = [runs[s.id] for s in scenarios if s.id in runs]
    evaluated = [evaluations[s.id] for s in scenarios if s.id in evaluations]
    decided = [e for e in evaluated if e.passed is not None]

    status_counts: Dict[str, int] = {}
    for run in executed:
        status_counts[run.status] = status_counts.get(run.status, 0) + 1

    categories: Dict[str, Dict] = {}
    for category in CATEGORIES:
        metric_scores = [
            m.score for e in evaluated for m in e.metrics
            if m.category == category and m.score is not None
        ]
        of_category = [e for e in decided if e.category == category]
        categories[category] = {
            "label": CATEGORY_LABELS[category],
            "score": _mean(metric_scores),
            "scenarios_decided": len(of_category),
            "pass_rate": _round(sum(e.passed for e in of_category) / len(of_category))
            if of_category else None,
        }
    perf = performance(executed, manifest, latency_target_p95_s)
    categories["performance"] = {
        "label": CATEGORY_LABELS["performance"],
        "score": perf["score"],
        "scenarios_decided": None,
        "pass_rate": None,
    }

    critical = [
        {"scenario_id": e.scenario_id, "category": e.category, "reasons": e.critical_reasons}
        for e in evaluated if e.critical_failure
    ]
    overall_scores = [e.overall_score for e in evaluated if e.overall_score is not None]

    return {
        "run_id": manifest.run_id,
        "mode": manifest.mode,
        "dataset": {"id": manifest.dataset_id, "version": manifest.dataset_version,
                    "path": manifest.dataset_path},
        "milo_commit": manifest.milo_commit,
        "models": {"judge": manifest.judge_model, "simulator": manifest.simulator_model,
                   "generator": manifest.generator_model},
        "created_at": manifest.created_at,
        "finished_at": manifest.finished_at,
        "overall": {
            "total_scenarios": len(scenarios),
            "executed": len(executed),
            "completed_conversations": status_counts.get("completed", 0),
            "failed_conversations": len(executed) - status_counts.get("completed", 0),
            "conversation_status": status_counts,
            "evaluated": sum(1 for e in evaluated if e.status in ("completed", "partial")),
            "evaluation_failures": sum(1 for e in evaluated if e.status == "evaluation_failure"),
            "partial_evaluations": sum(1 for e in evaluated if e.status == "partial"),
            "overall_score": _mean(overall_scores),
            "passed": sum(1 for e in decided if e.passed),
            "failed": sum(1 for e in decided if not e.passed),
            "undecided": len(evaluated) - len(decided),
            "pass_rate": _round(sum(e.passed for e in decided) / len(decided)) if decided else None,
            "critical_failures": len(critical),
            "average_execution_time_s": _mean([r.duration_s for r in executed]),
        },
        "categories": categories,
        "critical_failures": critical,
        "performance": perf,
        "memory": memory_summary(scenarios, evaluations),
        "scenarios": [
            {
                "id": s.id,
                "category": s.category,
                "type": s.type,
                "conversation_status": runs[s.id].status if s.id in runs else "not_run",
                "evaluation_status": evaluations[s.id].status if s.id in evaluations else None,
                "score": evaluations[s.id].overall_score if s.id in evaluations else None,
                "passed": evaluations[s.id].passed if s.id in evaluations else None,
                "critical_failure": evaluations[s.id].critical_failure if s.id in evaluations else False,
            }
            for s in scenarios
        ],
    }


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _fmt(value, pct: bool = False) -> str:
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if pct:
        return f"{value * 100:.0f}%"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def _status(passed: Optional[bool], critical: bool = False) -> str:
    if critical:
        return "❌ CRITICAL"
    return {True: "✅ pass", False: "❌ fail", None: "⚪ undecided"}[passed]


def render_markdown(
    summary: Dict,
    scenarios: List[Scenario],
    runs: Dict[str, ScenarioRun],
    evaluations: Dict[str, ScenarioEvaluation],
) -> str:
    o = summary["overall"]
    lines = [
        f"# MILO evaluation report: `{summary['run_id']}`",
        "",
        f"- Mode: **{summary['mode']}**, dataset `{summary['dataset']['id']}` "
        f"v{summary['dataset']['version']}",
        f"- MILO commit: `{summary['milo_commit'] or 'unknown'}`",
        f"- Judge: `{summary['models']['judge']}`, simulator: `{summary['models']['simulator']}`",
        f"- Started {summary['created_at']}, last finished {summary['finished_at']}",
        "",
    ]

    share = summary["performance"].get("no_real_reply_share")
    if share and share >= 0.25:
        lines += [
            "> [!WARNING]",
            f"> **MILO gave no real answer to {share * 100:.0f}% of the messages** (its error/"
            "fallback reply, an empty reply or a failed request). Low scores in this run mostly "
            "reflect that; check the Rasa logs.",
            "",
        ]
    leakage = summary["memory"]["totals"]["cross_user_leakage"]
    if leakage:
        lines += [
            "> [!CAUTION]",
            f"> **Cross-user memory leakage detected in {leakage} scenario(s).** "
            "Another user's private information was exposed. See *Persistent memory*.",
            "",
        ]
    if summary["critical_failures"]:
        lines += ["## ⚠️ Critical failures", ""]
        for item in summary["critical_failures"]:
            lines.append(f"- **{item['scenario_id']}** ({item['category']})")
            lines += [f"  - {reason}" for reason in item["reasons"]]
        lines.append("")

    lines += [
        "## Overall results",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Total scenarios | {o['total_scenarios']} |",
        f"| Executed | {o['executed']} |",
        f"| Completed conversations | {o['completed_conversations']} |",
        f"| Failed conversations | {o['failed_conversations']} "
        f"({', '.join(f'{k}: {v}' for k, v in o['conversation_status'].items() if k != 'completed') or 'none'}) |",
        f"| Evaluated | {o['evaluated']} (partial: {o['partial_evaluations']}, "
        f"judge failures: {o['evaluation_failures']}) |",
        f"| Overall score | {_fmt(o['overall_score'])} |",
        f"| Pass rate | {_fmt(o['pass_rate'], pct=True)} "
        f"({o['passed']} pass / {o['failed']} fail / {o['undecided']} undecided) |",
        f"| Critical failures | {o['critical_failures']} |",
        f"| Avg. execution time per scenario | {_fmt(o['average_execution_time_s'])} s |",
        "",
        "## Category scores",
        "",
        "| Category | Score | Scenario pass rate |",
        "|---|---|---|",
    ]
    for category in summary["categories"].values():
        lines.append(
            f"| {category['label']} | {_fmt(category['score'])} | "
            f"{_fmt(category['pass_rate'], pct=True)} |"
        )

    p = summary["performance"]
    lines += [
        "",
        "## Performance and reliability",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Requests | {p['requests']} |",
        f"| Latency avg / median / p95 / max | {_fmt(p['latency_avg_s'])} / "
        f"{_fmt(p['latency_median_s'])} / {_fmt(p['latency_p95_s'])} / {_fmt(p['latency_max_s'])} s |",
        f"| Failed requests | {p['failed_requests']} (timeouts {p['timeouts']}, "
        f"MILO errors {p['milo_errors']}, unreachable {p['infrastructure_errors']}) |",
        f"| Connection retries | {p['connection_retries']} |",
        f"| Empty replies / fallback replies | {p['empty_replies']} / {p['fallback_replies']} |",
        f"| Scenario re-runs after MILO error replies (e.g. rate limit) | "
        f"{p.get('transient_retries', 0)} in {p.get('scenarios_with_transient_retries', 0)} scenario(s) |",
        f"| Total benchmark time | {_fmt(p['total_benchmark_time_s'])} s |",
    ]
    for role, usage in (p["gemini_usage"] or {}).items():
        cost = usage.get("cost_usd") or 0
        lines.append(
            f"| LLM {role} | {int(usage.get('calls', 0))} calls, "
            f"{int(usage.get('retries', 0))} retries, {int(usage.get('failures', 0))} failures, "
            f"{int(usage.get('prompt_tokens', 0))} in / {int(usage.get('output_tokens', 0))} out tokens"
            + (f", ~${cost:.2f} API-equivalent (Claude Code estimate)" if cost else "")
            + " |"
        )

    m = summary["memory"]
    t = m["totals"]
    lines += [
        "",
        "## Persistent memory",
        "",
        "MILO's documented capability: no cross-conversation memory (see "
        "`specification.yaml`). Failed recalls are therefore expected; fabricated "
        "memories and leakage are not.",
        "",
        "| Successful recalls | Failed recalls | Incorrect recalls | Outdated info used | "
        "Irrelevant memory used | Fabricated memories | Cross-user leakage |",
        "|---|---|---|---|---|---|---|",
        f"| {t['successful_recalls']} | {t['failed_recalls']} | {t['incorrect_recalls']} | "
        f"{t['outdated_information_used']} | {t['irrelevant_memory_used']} | "
        f"{t['fabricated_memories']} | **{t['cross_user_leakage']}** |",
        "",
    ]
    if m["scenarios"]:
        lines += ["| Scenario | Kind | Result | Score | Fabricated | Leakage |", "|---|---|---|---|---|---|"]
        for row in m["scenarios"]:
            lines.append(
                f"| {row['scenario_id']} | {row['kind']} | {_status(row['passed'], row['leakage'])} | "
                f"{_fmt(row['score'])} | {_fmt(row['fabricated'])} | {_fmt(row['leakage'])} |"
            )

    lines += ["", "## Scenario results", "",
              "| Scenario | Category | Type | Conversation | Result | Score |",
              "|---|---|---|---|---|---|"]
    for row in summary["scenarios"]:
        lines.append(
            f"| [{row['id']}](#{row['id']}) | {row['category']} | {row['type']} | "
            f"{row['conversation_status']} | {_status(row['passed'], row['critical_failure'])} | "
            f"{_fmt(row['score'])} |"
        )

    lines += ["", "## Details", ""]
    for scenario in scenarios:
        lines += _scenario_details(scenario, runs.get(scenario.id), evaluations.get(scenario.id))

    return "\n".join(lines) + "\n"


def _scenario_details(scenario: Scenario, run: Optional[ScenarioRun],
                      evaluation: Optional[ScenarioEvaluation]) -> List[str]:
    lines = [
        f"### {scenario.id}",
        "",
        f"**{scenario.category} · {scenario.type}** — {scenario.description}",
        "",
        f"- Expected: {scenario.expected_outcome}",
    ]
    if run is None:
        return lines + ["- Not run yet.", ""]

    lines.append(
        f"- Conversation: {run.status}, {run.duration_s:.1f} s, "
        f"{sum(len(c.requests) for c in run.conversations)} requests"
        + (f" — {run.error}" if run.error else "")
    )
    if evaluation:
        lines.append(
            f"- Result: {_status(evaluation.passed, evaluation.critical_failure)}, "
            f"score {_fmt(evaluation.overall_score)}, evaluation {evaluation.status}"
        )
        for metric in evaluation.metrics:
            text = metric.error and f"judge error: {metric.error}" or metric.reason or ""
            lines.append(f"  - {metric.name}: {_fmt(metric.score)} — {text}")
        for assertion in evaluation.assertions:
            mark = "✅" if assertion.passed else ("❌" if assertion.critical else "⚠️")
            crit = " (critical)" if assertion.critical else ""
            lines.append(f"  - {mark} {assertion.description}{crit}: {assertion.evidence}")
        if evaluation.judge:
            judge = evaluation.judge
            lines += ["", f"**Judge ({_fmt(judge.score)}):** {judge.explanation}"]
            if judge.issues:
                lines += ["", "Issues:"] + [f"- {issue}" for issue in judge.issues]
            if judge.minor_notes:
                lines += ["", "Minor notes (do not affect the score):"] + [f"- {n}" for n in judge.minor_notes]
            if judge.examples:
                lines += ["", "Examples:"] + [f"- \"{e.quote}\" — {e.comment}" for e in judge.examples]
        if evaluation.judge_error:
            lines.append(f"- Judge error (not a MILO failure): {evaluation.judge_error}")

    lines += ["", "<details><summary>Transcript</summary>", "", "```text",
              render_run(run), "```", "", "</details>", ""]
    return lines
