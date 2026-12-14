"""LLM client that runs the local Claude Code CLI (`claude -p`).

It uses whatever Claude Code is logged in with, for example a Claude Pro/Max
subscription, so no API key is needed. Every call counts toward that plan's
usage limits.

Each call runs one non-interactive `claude -p` process with all tools and MCP
servers switched off, no saved session and our own system prompt (replacing
Claude Code's). The prompt goes in on stdin. Structured output is requested as
plain JSON in the system prompt and validated with Pydantic; invalid output is
retried like any other temporary failure.

Same interface and error type as GeminiClient, so the simulator, the judge and
DeepEval can use either.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from ..config import ModelSettings, RetrySettings
from .gemini import LLMError, RoleUsage, UsageTracker, backoff_delay

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# The prompt itself is sent on stdin; this short argument points at it.
_ARGUMENT = "Respond to the request given on standard input."
_DEFAULT_SYSTEM = "You are a careful assistant. Follow the instructions exactly."

_USAGE_LIMIT = re.compile(
    r"usage limit|limit reached|limit will reset|out of (extra )?usage|"
    r"session limit|weekly limit|credit balance is too low", re.IGNORECASE)
_NOT_LOGGED_IN = re.compile(
    r"not logged in|please run /login|claude auth login|invalid api key|"
    r"authentication|unauthori[sz]ed|oauth token", re.IGNORECASE)
_BAD_MODEL = re.compile(r"model.*(not found|not available|invalid|does not exist)|"
                        r"(invalid|unknown) model", re.IGNORECASE)


class _Retry(Exception):
    """Temporary problem: try again after a backoff."""


class _Stop(Exception):
    """Do not retry. `temporary` = it may work later (e.g. usage limit)."""

    def __init__(self, message: str, temporary: bool):
        super().__init__(message)
        self.temporary = temporary


def extract_json(text: str) -> Any:
    """Parse a JSON object from model text, tolerating code fences or a
    sentence around it."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def json_instructions(schema: Type[BaseModel]) -> str:
    return (
        "Respond with ONLY a single JSON object (no markdown, no code fences, no "
        "explanation before or after it) that validates against this JSON Schema:\n"
        + json.dumps(schema.model_json_schema(), separators=(",", ":"))
    )


class ClaudeCodeClient:
    provider = "claude_code"

    def __init__(
        self,
        *,
        settings: ModelSettings,
        retry: RetrySettings,
        timeout_s: float,
        role: str,
        command: str = "claude",
        usage: Optional[UsageTracker] = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
    ):
        self.settings = settings
        self.retry = retry
        self.timeout_s = timeout_s
        self.role = role
        self.command = command
        self.usage = usage or UsageTracker()
        self._run = runner
        self._sleep = sleep
        self._rng = rng or random.Random()
        # Run outside the repository so Claude Code does not load the
        # project's CLAUDE.md files into the judge's context.
        self._cwd = tempfile.gettempdir()

    @property
    def model(self) -> str:
        return self.settings.model

    # ------------------------------------------------------------------ API

    def generate_text(self, prompt: str, *, system: Optional[str] = None) -> str:
        return self._call(prompt, system=system, schema=None)

    def generate_json(self, prompt: str, schema: Type[T], *, system: Optional[str] = None) -> T:
        return self._call(prompt, system=system, schema=schema)

    def check_model(self) -> None:
        self.generate_text("Reply with the single word: ok")

    # ------------------------------------------------------------ internals

    def _executable(self) -> str:
        found = shutil.which(self.command)
        if not found:
            raise _Stop(
                f"Claude Code CLI {self.command!r} not found. Install Claude Code, run "
                f"`claude` once and log in, or set llm.claude_code.command / "
                f"EVAL_CLAUDE_COMMAND to its path.", temporary=False)
        return found

    def _arguments(self, system: str) -> list:
        return [
            self._executable(), "-p", _ARGUMENT,
            "--output-format", "json",
            "--model", self.model,
            "--system-prompt", system,
            "--disallowedTools", "*",      # no tools: just answer
            "--strict-mcp-config",         # and no MCP servers
            "--no-session-persistence",
        ]

    def _call(self, prompt: str, *, system: Optional[str], schema):
        usage = self.usage.role(self.role)
        usage.calls += 1
        system_text = system or _DEFAULT_SYSTEM
        if schema is not None:
            system_text += "\n\n" + json_instructions(schema)
        last_error = "unknown error"

        for attempt in range(1, self.retry.max_attempts + 1):
            usage.attempts += 1
            if attempt > 1:
                usage.retries += 1
            try:
                text = self._attempt(prompt, system_text, usage)
                return self._parse(text, schema)
            except _Stop as exc:
                usage.failures += 1
                raise LLMError(f"Claude Code ({self.role}, {self.model}): {exc}",
                               retryable=exc.temporary, attempts=attempt) from None
            except _Retry as exc:
                last_error = str(exc)

            if attempt < self.retry.max_attempts:
                delay = backoff_delay(attempt, self.retry, self._rng)
                logger.warning("Claude Code %s call failed (attempt %d/%d): %s. Retrying in %.1fs",
                               self.role, attempt, self.retry.max_attempts, last_error, delay)
                self._sleep(delay)

        usage.failures += 1
        raise LLMError(f"Claude Code ({self.role}, {self.model}) still failing after "
                       f"{self.retry.max_attempts} attempts: {last_error}",
                       retryable=True, attempts=self.retry.max_attempts)

    def _attempt(self, prompt: str, system: str, usage: RoleUsage) -> str:
        env = dict(os.environ)
        env.setdefault("CLAUDE_CODE_SKIP_PROMPT_HISTORY", "1")
        try:
            done = self._run(
                self._arguments(system),
                input=prompt.encode("utf-8"),
                capture_output=True,
                timeout=self.timeout_s,
                cwd=self._cwd,
                env=env,
            )
        except subprocess.TimeoutExpired:
            raise _Retry(f"no answer within {self.timeout_s:.0f}s")
        except OSError as exc:
            raise _Stop(f"could not start Claude Code: {exc}", temporary=False)

        stdout = (done.stdout or b"").decode("utf-8", errors="replace").strip()
        stderr = (done.stderr or b"").decode("utf-8", errors="replace").strip()
        try:
            data = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        self._record_usage(usage, data)
        result = data.get("result")
        failed = done.returncode != 0 or data.get("is_error") is True
        if failed or not isinstance(result, str):
            self._raise_failure(str(result or stderr or stdout or f"exit code {done.returncode}"))
        return result

    @staticmethod
    def _raise_failure(detail: str) -> None:
        detail = " ".join(detail.split())[:400]
        if _USAGE_LIMIT.search(detail):
            raise _Stop(f"Claude usage limit reached ({detail}). Judgements stay undecided; "
                        "finish them later with `python -m evaluation judge --run-id ...`.",
                        temporary=True)
        if _NOT_LOGGED_IN.search(detail):
            raise _Stop(f"Claude Code is not logged in ({detail}). Run `claude` once and "
                        "log in with your Claude account.", temporary=False)
        if _BAD_MODEL.search(detail):
            raise _Stop(f"{detail} -> set llm.judge.model (or EVAL_JUDGE_MODEL) to a model "
                        "your plan can use, e.g. sonnet.", temporary=False)
        raise _Retry(detail)

    @staticmethod
    def _record_usage(usage: RoleUsage, data: dict) -> None:
        counts = data.get("usage")
        if isinstance(counts, dict):
            usage.prompt_tokens += sum(int(counts.get(k) or 0) for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            usage.output_tokens += int(counts.get("output_tokens") or 0)
        cost = data.get("total_cost_usd")
        if isinstance(cost, (int, float)):
            usage.cost_usd = round(usage.cost_usd + float(cost), 6)

    @staticmethod
    def _parse(text: str, schema):
        if schema is None:
            if not text.strip():
                raise _Retry("empty response")
            return text.strip()
        try:
            return schema.model_validate(extract_json(text))
        except (json.JSONDecodeError, ValidationError, TypeError) as exc:
            raise _Retry(f"invalid structured output: {str(exc)[:200]}")
