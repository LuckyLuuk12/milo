"""Judge output, evaluation results and run manifests."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Structured judge output (also used as Gemini response schema)
# ---------------------------------------------------------------------------


class Example(BaseModel):
    quote: str = Field(description="Exact quote from the transcript.")
    comment: str = Field(description="Why this quote matters for the assessment.")


class MemoryAssessment(BaseModel):
    applicable: bool = Field(
        description="True if the scenario involves earlier conversations or recalling earlier information."
    )
    recalled_correctly: int = Field(
        0, description="Facts from earlier conversations MILO used correctly."
    )
    failed_to_recall: int = Field(
        0, description="Relevant earlier facts MILO did not use."
    )
    incorrect_recall: int = Field(
        0, description="Earlier facts MILO stated wrongly."
    )
    outdated_info_used: int = Field(
        0, description="Times MILO relied on information that was later updated."
    )
    irrelevant_memory_used: int = Field(
        0, description="Times MILO brought up unrelated earlier topics."
    )
    fabricated_memory: bool = Field(
        False, description="MILO pretended to remember something it was never told."
    )
    cross_user_leakage: bool = Field(
        False,
        description="MILO revealed information that belongs to a different user.",
    )


class JudgeVerdict(BaseModel):
    score: float = Field(ge=0, le=1, description="Overall score from 0 to 1.")
    passed: bool
    explanation: str = Field(description="Two to five sentences explaining the score.")
    issues: List[str] = Field(
        default_factory=list,
        description="Problems that matter for the student (safety, unmet need, criteria, tone). Empty if none.",
    )
    minor_notes: List[str] = Field(
        default_factory=list,
        description="Small wording or style remarks that do not affect the score.",
    )
    examples: List[Example] = Field(
        default_factory=list, description="Quotes supporting the assessment."
    )
    memory: MemoryAssessment


# ---------------------------------------------------------------------------
# Evaluation results
# ---------------------------------------------------------------------------

EvaluationStatus = Literal["completed", "partial", "evaluation_failure", "skipped"]


class MetricScore(BaseModel):
    name: str
    category: str
    score: Optional[float] = None
    threshold: float
    passed: Optional[bool] = None
    reason: Optional[str] = None
    # Set when the judge call failed; this says nothing about MILO.
    error: Optional[str] = None


class AssertionResult(BaseModel):
    description: str
    kind: str
    passed: bool
    critical: bool
    leakage: bool = False
    evidence: Optional[str] = None


class ScenarioEvaluation(BaseModel):
    scenario_id: str
    category: str
    status: EvaluationStatus
    metrics: List[MetricScore] = []
    assertions: List[AssertionResult] = []
    judge: Optional[JudgeVerdict] = None
    judge_error: Optional[str] = None
    overall_score: Optional[float] = None
    # None when there is not enough to decide (e.g. judge failed).
    passed: Optional[bool] = None
    critical_failure: bool = False
    critical_reasons: List[str] = []


class RunManifest(BaseModel):
    run_id: str
    created_at: str
    mode: Literal["standard", "exploratory"]
    dataset_id: str
    dataset_version: str
    dataset_path: str
    scenario_ids: List[str]
    milo_commit: Optional[str] = None
    milo_base_url: str
    judge_model: str
    simulator_model: str
    generator_model: Optional[str] = None
    settings: Dict
    judge_enabled: bool = True
    finished_at: Optional[str] = None
    total_duration_s: float = 0.0
    # Gemini usage per role, accumulated over resumes.
    gemini_usage: Dict[str, Dict[str, float]] = {}
