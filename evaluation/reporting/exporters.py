"""Write results.json, report.md and report.html for a run directory."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Tuple

from ..runner import RunStore, write_json
from .html import render_html
from .reporter import build_summary, render_markdown


def export_run(store: RunStore, *, latency_target_p95_s: float) -> Tuple[Path, Path, Dict]:
    manifest = store.load_manifest()
    scenarios = store.load_scenarios()
    runs = {s.id: r for s in scenarios if (r := store.load_run(s.id))}
    evaluations = {s.id: e for s in scenarios if (e := store.load_evaluation(s.id))}

    summary = build_summary(manifest, scenarios, runs, evaluations,
                            latency_target_p95_s=latency_target_p95_s)
    json_path = store.root / "results.json"
    md_path = store.root / "report.md"

    write_json(json_path, {
        "summary": summary,
        "manifest": manifest.model_dump(mode="json"),
        "evaluations": [e.model_dump(mode="json") for e in evaluations.values()],
    })
    md_path.write_text(render_markdown(summary, scenarios, runs, evaluations), encoding="utf-8")
    (store.root / "report.html").write_text(
        render_html(summary, scenarios, runs, evaluations), encoding="utf-8")
    return json_path, md_path, summary
