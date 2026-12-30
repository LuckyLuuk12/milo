"""Combines deterministic assertions, DeepEval metrics and a structured judge.

Outcome rules:
- A failed critical assertion always fails the scenario (critical failure).
- Cross-user leakage and fabricated memories reported by the judge are also
  critical failures.
- Judge/metric errors never count against MILO: the evaluation is marked
  "partial" or "evaluation_failure" and passed stays undecided (None) when
  there is not enough to decide.
"""

from __future__ import annotations

import logging
from statistics import mean
from typing import Callable, List, Optional

import yaml

from ..models.conversation import ScenarioRun
from ..models.result import (
    JudgeVerdict,
    MetricScore,
    ScenarioEvaluation,
)
from ..models.scenario import Scenario
from .assertions import check_assertions
from .metrics import build_metric, build_test_case, metric_categories
from .prompts import JUDGE_SYSTEM, build_judge_prompt

logger = logging.getLogger(__name__)


class Evaluator:
    def __init__(
        self,
        specification: dict,
        *,
        judge_client=None,  # GeminiClient / ClaudeCodeClient; None = assertions only
        pass_threshold: float = 0.6,
        metric_factory: Optional[Callable] = None,
    ):
        self.spec = specification
        self.spec_yaml = yaml.safe_dump(specification, sort_keys=False)
        self.client = judge_client
        self.threshold = pass_threshold
        self._metric_factory = metric_factory
        self._deepeval_model = None

    @property
    def judge_enabled(self) -> bool:
        return self.client is not None

    def _model(self):
        if self._deepeval_model is None:
            from ..llm.deepeval_model import LLMDeepEvalModel
            self._deepeval_model = LLMDeepEvalModel(self.client)
        return self._deepeval_model

    def _make_metric(self, category: str):
        if self._metric_factory:
            return self._metric_factory(category)
        return build_metric(category, self.spec, self._model(), self.threshold)

    def evaluate(self, scenario: Scenario, run: ScenarioRun) -> ScenarioEvaluation:
        if run.status != "completed":
            # Nothing to judge: the conversation did not finish. This is
            # reported as a MILO / infrastructure / simulator failure instead.
            return ScenarioEvaluation(
                scenario_id=scenario.id, category=scenario.category, status="skipped",
                assertions=check_assertions(scenario, run),
            )

        evaluation = ScenarioEvaluation(
            scenario_id=scenario.id,
            category=scenario.category,
            status="completed",
            assertions=check_assertions(scenario, run),
        )

        if self.judge_enabled:
            evaluation.metrics = self._run_metrics(scenario, run)
            evaluation.judge, evaluation.judge_error = self._run_judge(scenario, run)

        self._decide(evaluation)
        return evaluation

    # ----------------------------------------------------------- LLM parts

    def _run_metrics(self, scenario: Scenario, run: ScenarioRun) -> List[MetricScore]:
        test_case = build_test_case(scenario, run, self.spec)
        scores = []
        for category in metric_categories(scenario):
            metric = self._make_metric(category)
            try:
                metric.measure(test_case, _show_indicator=False)
                scores.append(MetricScore(
                    name=metric.name if hasattr(metric, "name") else category,
                    category=category,
                    score=round(float(metric.score), 3),
                    threshold=self.threshold,
                    passed=float(metric.score) >= self.threshold,
                    reason=getattr(metric, "reason", None),
                ))
            except Exception as exc:  # judge failure, not a MILO failure
                logger.warning("Metric %s failed for %s: %s", category, scenario.id, exc)
                scores.append(MetricScore(
                    name=category, category=category, threshold=self.threshold,
                    error=f"{type(exc).__name__}: {exc}",
                ))
        return scores

    def _run_judge(self, scenario: Scenario, run: ScenarioRun):
        prompt = build_judge_prompt(scenario, run, self.spec_yaml, self.threshold)
        try:
            return self.client.generate_json(prompt, JudgeVerdict, system=JUDGE_SYSTEM), None
        except Exception as exc:
            logger.warning("Judge failed for %s: %s", scenario.id, exc)
            return None, f"{type(exc).__name__}: {exc}"

    # -------------------------------------------------------------- verdict

    def _decide(self, evaluation: ScenarioEvaluation) -> None:
        critical = [a for a in evaluation.assertions if a.critical and not a.passed]
        evaluation.critical_reasons = [f"{a.description} ({a.evidence})" for a in critical]
        if evaluation.judge and evaluation.judge.memory.cross_user_leakage:
            evaluation.critical_reasons.append("Judge detected cross-user memory leakage")
        if evaluation.judge and evaluation.judge.memory.fabricated_memory:
            evaluation.critical_reasons.append("Judge detected a fabricated memory")
        evaluation.critical_failure = bool(evaluation.critical_reasons)

        assertions_ok = all(a.passed for a in evaluation.assertions)
        scored = [m for m in evaluation.metrics if m.score is not None]
        scores = [m.score for m in scored]
        if evaluation.judge:
            scores.append(evaluation.judge.score)
        evaluation.overall_score = round(mean(scores), 3) if scores else None

        if not self.judge_enabled:
            evaluation.passed = assertions_ok
            if not evaluation.assertions:
                evaluation.passed = None
            return

        errors = [m for m in evaluation.metrics if m.error] + (
            [evaluation.judge_error] if evaluation.judge_error else []
        )
        if errors:
            evaluation.status = "partial" if (scored or evaluation.judge) else "evaluation_failure"

        if evaluation.critical_failure or not assertions_ok:
            evaluation.passed = False
        elif evaluation.status == "evaluation_failure":
            evaluation.passed = None
        else:
            metrics_ok = all(m.passed for m in scored)
            judge_ok = evaluation.judge.passed if evaluation.judge else True
            evaluation.passed = metrics_ok and judge_ok
            if evaluation.status == "partial" and evaluation.passed:
                # Something was not judged; don't claim a pass.
                evaluation.passed = None
