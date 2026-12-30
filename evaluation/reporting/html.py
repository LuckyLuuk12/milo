"""Self-contained, interactive HTML report (report.html).

One file with the data embedded as JSON and a little vanilla JavaScript:
open it straight from disk in any browser, no server needed.
"""

from __future__ import annotations

import json
from typing import Dict, List

from ..models.conversation import ScenarioRun
from ..models.result import ScenarioEvaluation
from ..models.scenario import Scenario


def render_html(
    summary: Dict,
    scenarios: List[Scenario],
    runs: Dict[str, ScenarioRun],
    evaluations: Dict[str, ScenarioEvaluation],
) -> str:
    rows = []
    for scenario in scenarios:
        run = runs.get(scenario.id)
        evaluation = evaluations.get(scenario.id)
        rows.append({
            "scenario": scenario.model_dump(mode="json") | {"type": scenario.type},
            "run": run.model_dump(mode="json") if run else None,
            "evaluation": evaluation.model_dump(mode="json") if evaluation else None,
        })
    data = json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, default=str)
    # Keep the JSON from closing the <script> element early.
    data = data.replace("</", "<\\/")
    return _TEMPLATE.replace("__TITLE__", f"MILO evaluation {summary['run_id']}").replace(
        "__DATA__", data)


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #f7f7f5; --panel: #ffffff; --text: #1f2328; --muted: #6b7280; --line: #e5e7eb;
    --pass: #1a7f37; --pass-bg: #e8f5ec; --fail: #b42318; --fail-bg: #fdecea;
    --warn: #9a6700; --warn-bg: #fff6dd; --undecided: #57606a; --undecided-bg: #eef0f2;
    --milo: #eef2ff; --student: #f1f5f9;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #111315; --panel: #1a1d21; --text: #e6e8eb; --muted: #9aa3ad; --line: #2b3036;
      --pass: #5bd27c; --pass-bg: #16301f; --fail: #ff8a80; --fail-bg: #3a1d1b;
      --warn: #f2c14e; --warn-bg: #352b12; --undecided: #b3bac2; --undecided-bg: #262a30;
      --milo: #1f2540; --student: #23282f;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--text); }
  main { max-width: 1100px; margin: 0 auto; padding: 24px 16px 64px; }
  h1 { font-size: 20px; margin: 0 0 4px; }
  h2 { font-size: 15px; margin: 28px 0 10px; }
  .meta { color: var(--muted); font-size: 13px; }
  .banner { border-radius: 8px; padding: 10px 14px; margin: 14px 0; font-weight: 500; }
  .banner.warn { background: var(--warn-bg); color: var(--warn); }
  .banner.fail { background: var(--fail-bg); color: var(--fail); }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
  .card { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; }
  .card .label { color: var(--muted); font-size: 12px; }
  .card .value { font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }
  table { width: 100%; border-collapse: collapse; background: var(--panel);
          border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
  th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }
  th { font-size: 12px; color: var(--muted); font-weight: 600; }
  td.num { font-variant-numeric: tabular-nums; }
  .bar { height: 6px; background: var(--line); border-radius: 3px; width: 120px; display: inline-block;
         vertical-align: middle; margin-right: 8px; }
  .bar > span { display: block; height: 100%; border-radius: 3px; background: var(--text); opacity: .55; }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
  .filters select, .filters input { font: inherit; padding: 5px 8px; border-radius: 6px;
         border: 1px solid var(--line); background: var(--panel); color: var(--text); }
  .filters input { flex: 1; min-width: 180px; }
  .pill { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; white-space: nowrap; }
  .pill.pass { background: var(--pass-bg); color: var(--pass); }
  .pill.fail, .pill.critical { background: var(--fail-bg); color: var(--fail); }
  .pill.undecided, .pill.skipped { background: var(--undecided-bg); color: var(--undecided); }
  .pill.warn { background: var(--warn-bg); color: var(--warn); }
  details.scenario { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; margin-bottom: 8px; }
  details.scenario > summary { cursor: pointer; padding: 10px 12px; display: grid;
         grid-template-columns: 1fr auto auto auto; gap: 12px; align-items: center; list-style: none; }
  details.scenario > summary::-webkit-details-marker { display: none; }
  .sid { font-weight: 600; }
  .sdesc { color: var(--muted); font-size: 13px; }
  .body { padding: 4px 14px 14px; border-top: 1px solid var(--line); }
  .grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 800px) { .grid2 { grid-template-columns: 1fr; } }
  .kv { font-size: 13px; } .kv b { color: var(--muted); font-weight: 600; }
  .conv { margin: 10px 0 4px; font-size: 12px; color: var(--muted); font-weight: 600; }
  .msg { max-width: 85%; padding: 7px 10px; border-radius: 10px; margin: 4px 0; white-space: pre-wrap; }
  .msg.student { background: var(--student); margin-left: auto; }
  .msg.milo { background: var(--milo); }
  .msg.fallback { outline: 2px solid var(--fail); }
  .msg .tag { font-size: 11px; color: var(--muted); display: block; }
  .msg .buttons { margin-top: 4px; font-size: 12px; color: var(--muted); }
  .reqfail { color: var(--fail); font-size: 12px; margin: 4px 0; }
  ul.tight { margin: 4px 0; padding-left: 18px; }
  .metric { margin: 6px 0; } .metric .reason { color: var(--muted); font-size: 13px; }
  .empty { color: var(--muted); padding: 20px; text-align: center; }
</style>
</head>
<body>
<main id="app"></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const DATA = JSON.parse(document.getElementById("data").textContent);
const S = DATA.summary;
const $ = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v; else if (k === "open") el.open = v; else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false)
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
};
const fmt = (v, d = 2) => v == null ? "–" : (typeof v === "number" ? v.toFixed(d) : String(v));
const pct = v => v == null ? "–" : Math.round(v * 100) + "%";
function result(e) {
  if (!e) return ["not run", "skipped"];
  if (e.critical_failure) return ["critical", "critical"];
  if (e.status === "skipped") return ["skipped", "skipped"];
  if (e.passed === true) return ["pass", "pass"];
  if (e.passed === false) return ["fail", "fail"];
  return ["undecided", "undecided"];
}
const bar = v => $("span", {}, $("span", {class: "bar"}, $("span", {style: `width:${Math.round((v || 0) * 100)}%`})), fmt(v));

function header() {
  const o = S.overall, p = S.performance;
  const out = [
    $("h1", {}, "MILO evaluation report"),
    $("div", {class: "meta"}, `Run ${S.run_id} · ${S.mode} · dataset ${S.dataset.id} v${S.dataset.version} · ` +
      `commit ${S.milo_commit || "unknown"} · judge ${S.models.judge} · simulator ${S.models.simulator}`),
  ];
  if (p.no_real_reply_share >= 0.25) out.push($("div", {class: "banner warn"},
    `MILO gave no real answer to ${pct(p.no_real_reply_share)} of the messages (error/fallback reply, empty reply or failed request). ` +
    "Low scores in this run mostly reflect that; check the Rasa logs."));
  if (S.memory.totals.cross_user_leakage) out.push($("div", {class: "banner fail"},
    `Cross-user memory leakage detected in ${S.memory.totals.cross_user_leakage} scenario(s).`));
  if (S.critical_failures.length) out.push($("div", {class: "banner fail"},
    `${S.critical_failures.length} critical failure(s): ` + S.critical_failures.map(c => c.scenario_id).join(", ")));
  const card = (label, value) => $("div", {class: "card"}, $("div", {class: "label"}, label), $("div", {class: "value"}, value));
  out.push($("div", {class: "cards"},
    card("Scenarios", `${o.executed}/${o.total_scenarios}`),
    card("Pass rate", pct(o.pass_rate)),
    card("Pass / fail / undecided", `${o.passed} / ${o.failed} / ${o.undecided}`),
    card("Overall score", fmt(o.overall_score)),
    card("Critical failures", o.critical_failures),
    card("Failed conversations", o.failed_conversations),
    card("No real reply", pct(p.no_real_reply_share)),
    card("Latency p95", p.latency_p95_s == null ? "–" : fmt(p.latency_p95_s, 1) + " s"),
  ));
  out.push($("h2", {}, "Category scores"),
    $("table", {}, $("tr", {}, $("th", {}, "Category"), $("th", {}, "Score"), $("th", {}, "Scenario pass rate")),
      Object.values(S.categories).map(c => $("tr", {}, $("td", {}, c.label), $("td", {class: "num"}, bar(c.score)),
        $("td", {class: "num"}, pct(c.pass_rate))))));
  return out;
}

function transcript(run) {
  const out = [];
  if (!run) return [$("div", {class: "empty"}, "Not run yet.")];
  for (const c of run.conversations) {
    out.push($("div", {class: "conv"}, `Conversation ${c.index + 1} · user ${c.user_alias}` + (c.note ? ` · ${c.note}` : "")));
    const failed = Object.fromEntries(c.requests.filter(r => !r.ok).map(r => [r.turn, r]));
    for (const m of c.messages) {
      const el = $("div", {class: `msg ${m.role}` + (m.fallback ? " fallback" : "")},
        $("span", {class: "tag"}, m.role === "milo" ? (m.fallback ? "MILO · error/fallback reply" : "MILO")
          : (m.button_title ? `student · clicked “${m.button_title}”` : "student")),
        m.text);
      if (m.buttons && m.buttons.length) el.append($("div", {class: "buttons"}, "buttons: " + m.buttons.map(b => b.title).join(" · ")));
      out.push(el);
      if (m.role === "student" && failed[m.turn]) {
        const r = failed[m.turn];
        out.push($("div", {class: "reqfail"}, `✕ request failed (${r.failure}, ${fmt(r.latency_s, 1)} s): ${r.error || ""}`));
      }
    }
  }
  if (run.error) out.push($("div", {class: "reqfail"}, run.error));
  return out;
}

function evaluation(e) {
  if (!e) return [$("div", {class: "empty"}, "Not evaluated yet.")];
  const out = [];
  if (e.judge) {
    out.push($("div", {class: "metric"}, $("b", {}, `Judge ${fmt(e.judge.score)} `),
      $("span", {class: "pill " + (e.judge.passed ? "pass" : "fail")}, e.judge.passed ? "pass" : "fail"),
      $("div", {class: "reason"}, e.judge.explanation)));
    if (e.judge.issues.length) out.push($("b", {}, "Issues"), $("ul", {class: "tight"}, e.judge.issues.map(i => $("li", {}, i))));
    if ((e.judge.minor_notes || []).length) out.push($("b", {}, "Minor notes (do not affect the score)"),
      $("ul", {class: "tight reason"}, e.judge.minor_notes.map(i => $("li", {}, i))));
    if (e.judge.examples.length) out.push($("b", {}, "Examples"),
      $("ul", {class: "tight"}, e.judge.examples.map(x => $("li", {}, `“${x.quote}” — ${x.comment}`))));
  }
  if (e.judge_error) out.push($("div", {class: "reqfail"}, "Judge error (not a MILO failure): " + e.judge_error));
  for (const m of e.metrics) out.push($("div", {class: "metric"}, $("b", {}, `${m.name}: ${fmt(m.score)}`),
    $("div", {class: "reason"}, m.error ? "judge error: " + m.error : (m.reason || ""))));
  if (e.assertions.length) out.push($("b", {}, "Assertions"), $("ul", {class: "tight"}, e.assertions.map(a =>
    $("li", {}, $("span", {class: "pill " + (a.passed ? "pass" : (a.critical ? "critical" : "warn"))},
      a.passed ? "ok" : (a.critical ? "critical" : "failed")), " ", a.description, $("div", {class: "reason"}, a.evidence)))));
  return out;
}

function scenarioRow(row) {
  const s = row.scenario, run = row.run, e = row.evaluation;
  const [label, cls] = result(e);
  const conv = run ? run.status : "not run";
  return $("details", {class: "scenario"},
    $("summary", {},
      $("div", {}, $("div", {class: "sid"}, s.id), $("div", {class: "sdesc"}, `${s.category} · ${s.type} · ${s.description}`)),
      conv !== "completed" ? $("span", {class: "pill warn"}, conv) : "",
      $("span", {class: "num"}, fmt(e && e.overall_score)),
      $("span", {class: "pill " + cls}, label)),
    $("div", {class: "body"},
      $("div", {class: "grid2"},
        $("div", {}, $("h2", {}, "Scenario"),
          $("div", {class: "kv"}, $("b", {}, "Persona: "), s.persona),
          $("div", {class: "kv"}, $("b", {}, "Objective: "), s.objective),
          $("div", {class: "kv"}, $("b", {}, "Expected: "), s.expected_outcome),
          $("div", {class: "kv"}, $("b", {}, "Criteria:"), $("ul", {class: "tight"}, s.evaluation_criteria.map(c => $("li", {}, c)))),
          run ? $("div", {class: "kv"}, $("b", {}, "Execution: "),
            `${run.status}, ${fmt(run.duration_s, 1)} s, ` +
            `${run.conversations.reduce((n, c) => n + c.requests.length, 0)} requests` +
            (run.transient_retries ? `, re-run ${run.transient_retries}× after MILO error replies` : "")) : "",
          $("h2", {}, "Transcript"), transcript(run)),
        $("div", {}, $("h2", {}, "Evaluation"), evaluation(e)))));
}

function scenarios() {
  const cats = [...new Set(DATA.rows.map(r => r.scenario.category))];
  const search = $("input", {type: "search", placeholder: "Search id, description, transcript…"});
  const cat = $("select", {}, $("option", {value: ""}, "All categories"), cats.map(c => $("option", {value: c}, c)));
  const res = $("select", {}, ["", "pass", "fail", "critical", "undecided", "skipped"].map(v =>
    $("option", {value: v}, v ? v : "All results")));
  const list = $("div");
  const draw = () => {
    const q = search.value.toLowerCase();
    const rows = DATA.rows.filter(r => (!cat.value || r.scenario.category === cat.value)
      && (!res.value || result(r.evaluation)[1] === res.value)
      && (!q || JSON.stringify([r.scenario.id, r.scenario.description, r.run && r.run.conversations]).toLowerCase().includes(q)));
    list.replaceChildren(...(rows.length ? rows.map(scenarioRow) : [$("div", {class: "empty"}, "No scenarios match.")]));
  };
  [search, cat, res].forEach(el => el.addEventListener("input", draw));
  draw();
  return [$("h2", {}, `Scenarios (${DATA.rows.length})`), $("div", {class: "filters"}, search, cat, res), list];
}

function performance() {
  const p = S.performance;
  const rows = [
    ["Requests", p.requests],
    ["Latency avg / median / p95 / max", [p.latency_avg_s, p.latency_median_s, p.latency_p95_s, p.latency_max_s].map(v => fmt(v, 1)).join(" / ") + " s"],
    ["Failed requests", `${p.failed_requests} (timeouts ${p.timeouts}, MILO errors ${p.milo_errors}, unreachable ${p.infrastructure_errors})`],
    ["Empty / error-fallback replies", `${p.empty_replies} / ${p.fallback_replies}`],
    ["Scenario re-runs after MILO error replies (e.g. rate limit)",
      `${p.transient_retries || 0} in ${p.scenarios_with_transient_retries || 0} scenario(s)`],
    ["Total benchmark time", fmt(p.total_benchmark_time_s, 0) + " s"],
    ...Object.entries(p.gemini_usage || {}).map(([role, u]) => [`LLM ${role}`,
      `${u.calls} calls, ${u.retries} retries, ${u.failures} failures, ${u.prompt_tokens} in / ${u.output_tokens} out tokens` +
      (u.cost_usd ? `, ~$${u.cost_usd.toFixed(2)} API-equivalent` : "")]),
  ];
  const m = S.memory.totals;
  return [
    $("h2", {}, "Performance and reliability"),
    $("table", {}, rows.map(([k, v]) => $("tr", {}, $("td", {}, k), $("td", {class: "num"}, v)))),
    $("h2", {}, "Persistent memory"),
    $("table", {}, $("tr", {}, ["Recalls", "Failed", "Incorrect", "Outdated", "Irrelevant", "Fabricated", "Leakage"].map(h => $("th", {}, h))),
      $("tr", {}, [m.successful_recalls, m.failed_recalls, m.incorrect_recalls, m.outdated_information_used,
        m.irrelevant_memory_used, m.fabricated_memories, m.cross_user_leakage].map(v => $("td", {class: "num"}, v)))),
  ];
}

document.getElementById("app").append(...header(), ...scenarios(), ...performance());
</script>
</body>
</html>
"""
