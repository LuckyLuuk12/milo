"""Benchmark settings: config.yaml plus environment overrides (the repo-root .env)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Literal, Optional

import yaml
from pydantic import BaseModel, Field

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
DEFAULT_CONFIG = EVAL_DIR / "config.yaml"


Provider = Literal["gemini", "claude_code"]


class ModelSettings(BaseModel):
    # "gemini": Google Gemini API (GEMINI_API_KEY).
    # "claude_code": the local Claude Code CLI (`claude -p`), using whatever it
    # is logged in with, e.g. a Claude Pro/Max subscription. No API key needed.
    provider: Provider = "gemini"
    model: str
    # Gemini only; the Claude Code CLI has no options for these.
    temperature: Optional[float] = None
    max_output_tokens: Optional[int] = None


class RetrySettings(BaseModel):
    max_attempts: int = Field(5, ge=1)
    initial_delay_s: float = 2.0
    max_delay_s: float = 60.0
    multiplier: float = 2.0
    jitter: float = Field(0.5, ge=0, le=1)


class ClaudeCodeSettings(BaseModel):
    # The Claude Code executable (name on PATH or full path).
    command: str = "claude"
    # One `claude -p` call; includes CLI start-up.
    timeout_s: float = 300


class LLMSettings(BaseModel):
    timeout_s: float = 90  # Gemini requests
    retry: RetrySettings = RetrySettings()
    claude_code: ClaudeCodeSettings = ClaudeCodeSettings()
    generator: ModelSettings
    simulator: ModelSettings
    judge: ModelSettings


class MiloSettings(BaseModel):
    base_url: str = "http://localhost:3000"
    api_mode: Literal["flask", "rasa"] = "flask"
    request_timeout_s: float = 75
    max_connection_retries: int = 2
    retry_delay_s: float = 2
    test_user_prefix: str = "evaluation_"
    fallback_patterns: List[str] = []
    # Replies that mean MILO's own LLM backend failed for a moment (e.g. a
    # rate limit), not a behaviour choice. A scenario that gets one is run
    # again from scratch, with fresh sender IDs, after a pause.
    transient_error_patterns: List[str] = []
    transient_error_retries: int = 2
    transient_error_backoff_s: float = 30


class BenchmarkSettings(BaseModel):
    dataset: str = "datasets/standard/milo_standard_v1.yaml"
    pass_threshold: float = 0.6
    max_simulated_turns: int = 6
    seed: int = 42
    latency_target_p95_s: float = 15
    between_turns_delay_s: float = 2
    between_scenarios_delay_s: float = 5


class GeneratorSettings(BaseModel):
    default_count: int = 10
    batch_size: int = 5
    output_dir: str = "datasets/generated"
    type_mix: Dict[str, float] = {
        "single_turn": 0.5,
        "multi_turn": 0.3,
        "multi_conversation": 0.2,
    }


class Settings(BaseModel):
    milo: MiloSettings
    llm: LLMSettings
    benchmark: BenchmarkSettings = BenchmarkSettings()
    generator: GeneratorSettings = GeneratorSettings()
    results_dir: str = "results"
    specification: str = "specification.yaml"
    # Never written to results or reports.
    gemini_api_key: Optional[str] = Field(None, exclude=True, repr=False)

    def path(self, relative: str) -> Path:
        """Resolve a path from the config relative to evaluation/."""
        path = Path(relative)
        return path if path.is_absolute() else EVAL_DIR / path

    def public_dict(self) -> dict:
        """Settings safe to store with results (no credentials)."""
        return self.model_dump(exclude={"gemini_api_key"})


# MILO's own .env at the repository root (shared GEMINI_API_KEY).
DEFAULT_ENV_FILE = REPO_DIR / ".env"


def _load_dotenv(env_file: Path) -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv is optional
        return
    # Real environment variables win over the .env file.
    load_dotenv(env_file, override=False)


def load_settings(
    config_path: Optional[Path] = None,
    env_file: Optional[Path] = DEFAULT_ENV_FILE,
) -> Settings:
    """env_file=None skips .env loading (used by the unit tests)."""
    if env_file is not None:
        _load_dotenv(env_file)

    with open(config_path or DEFAULT_CONFIG, encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}

    if "gemini" in raw and "llm" not in raw:  # config files from before the rename
        raw["llm"] = raw.pop("gemini")
    settings = Settings.model_validate(raw)

    env = os.environ
    if env.get("MILO_BASE_URL"):
        settings.milo.base_url = env["MILO_BASE_URL"]
    if env.get("MILO_API_MODE"):
        settings.milo.api_mode = env["MILO_API_MODE"]  # type: ignore[assignment]
    if env.get("MILO_REQUEST_TIMEOUT_S"):
        settings.milo.request_timeout_s = float(env["MILO_REQUEST_TIMEOUT_S"])
    if env.get("EVAL_TURN_DELAY_S"):
        settings.benchmark.between_turns_delay_s = float(env["EVAL_TURN_DELAY_S"])
    if env.get("EVAL_SCENARIO_DELAY_S"):
        settings.benchmark.between_scenarios_delay_s = float(env["EVAL_SCENARIO_DELAY_S"])
    if env.get("MILO_TEST_USER_PREFIX"):
        settings.milo.test_user_prefix = env["MILO_TEST_USER_PREFIX"]
    for role in ("generator", "simulator", "judge"):
        role_settings: ModelSettings = getattr(settings.llm, role)
        provider = env.get(f"EVAL_{role.upper()}_PROVIDER")
        if provider:
            role_settings.provider = ModelSettings.model_validate(
                {"provider": provider, "model": "x"}).provider
        if env.get(f"EVAL_{role.upper()}_MODEL"):
            role_settings.model = env[f"EVAL_{role.upper()}_MODEL"]
    if env.get("EVAL_CLAUDE_COMMAND"):
        settings.llm.claude_code.command = env["EVAL_CLAUDE_COMMAND"]

    settings.gemini_api_key = env.get("GEMINI_API_KEY") or None
    settings.milo.base_url = settings.milo.base_url.rstrip("/")
    return settings


def load_specification(settings: Settings) -> dict:
    with open(settings.path(settings.specification), encoding="utf-8") as handle:
        return yaml.safe_load(handle)
