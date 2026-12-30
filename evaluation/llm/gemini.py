"""Gemini client with exponential backoff, jitter and usage tracking.

Retryable: HTTP 408/429/5xx, timeouts, connection problems and malformed
structured output. Everything else (bad API key, invalid model, 4xx) fails
immediately with a clear message.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from ..config import ModelSettings, RetrySettings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
_NETWORK_ERROR_NAMES = re.compile(
    r"Timeout|Connect|Transport|Network|RemoteProtocol|ReadError|WriteError"
)


class LLMError(Exception):
    """An LLM call (Gemini or Claude Code) failed. `retryable` tells whether it
    was a temporary problem (retries exhausted, busy, usage limit) or a
    permanent one (bad key/model, not logged in)."""

    def __init__(self, message: str, *, retryable: bool, attempts: int):
        super().__init__(message)
        self.retryable = retryable
        self.attempts = attempts


GeminiError = LLMError  # older name, still used in places


@dataclass
class RoleUsage:
    calls: int = 0
    attempts: int = 0
    retries: int = 0
    failures: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    # Claude Code reports an API-equivalent cost estimate (also on a subscription).
    cost_usd: float = 0.0

    def as_dict(self) -> Dict[str, float]:
        return dict(self.__dict__)


@dataclass
class UsageTracker:
    """LLM usage per role (generator, simulator, judge)."""

    roles: Dict[str, RoleUsage] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def role(self, name: str) -> RoleUsage:
        with self._lock:
            return self.roles.setdefault(name, RoleUsage())

    def as_dict(self) -> Dict[str, Dict[str, float]]:
        return {name: usage.as_dict() for name, usage in self.roles.items()}


def classify_exception(exc: BaseException) -> tuple[bool, str]:
    """Return (retryable, description) for an exception from the SDK."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        status = getattr(exc, "status", None) or ""
        retryable = code in RETRYABLE_STATUS or code >= 500
        return retryable, f"HTTP {code} {status}".strip()

    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True, type(exc).__name__

    if _NETWORK_ERROR_NAMES.search(type(exc).__name__):
        return True, type(exc).__name__

    return False, type(exc).__name__


def backoff_delay(attempt: int, retry: RetrySettings, rng: random.Random) -> float:
    """Delay before retry number `attempt` (1-based), with jitter."""
    base = min(retry.max_delay_s, retry.initial_delay_s * retry.multiplier ** (attempt - 1))
    jitter = rng.uniform(-retry.jitter, retry.jitter)
    return max(0.0, base * (1 + jitter))


class GeminiClient:
    provider = "gemini"
    def __init__(
        self,
        *,
        api_key: Optional[str],
        settings: ModelSettings,
        retry: RetrySettings,
        timeout_s: float,
        role: str,
        usage: Optional[UsageTracker] = None,
        sdk_client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
    ):
        if sdk_client is None:
            if not api_key:
                raise GeminiError(
                    "GEMINI_API_KEY is not set. Add it to the .env file in the "
                    "repository root (see .env.example) or export it.",
                    retryable=False,
                    attempts=0,
                )
            from google import genai

            sdk_client = genai.Client(api_key=api_key)

        self._client = sdk_client
        self.settings = settings
        self.retry = retry
        self.timeout_s = timeout_s
        self.role = role
        self.usage = usage or UsageTracker()
        self._sleep = sleep
        self._rng = rng or random.Random()

    @property
    def model(self) -> str:
        return self.settings.model

    # ------------------------------------------------------------------ API

    def generate_text(self, prompt: str, *, system: Optional[str] = None) -> str:
        return self._call(prompt, system=system, schema=None)

    def generate_json(
        self, prompt: str, schema: Type[T], *, system: Optional[str] = None
    ) -> T:
        return self._call(prompt, system=system, schema=schema)

    def check_model(self) -> None:
        """One tiny call, so a wrong model name or key stops the run before
        any scenario is executed. Raises GeminiError."""
        self.generate_text("Reply with the single word: ok")

    # ------------------------------------------------------------ internals

    def _config(self, system: Optional[str], schema: Optional[Type[BaseModel]]):
        from google.genai import types

        kwargs: Dict[str, Any] = {
            "http_options": types.HttpOptions(timeout=int(self.timeout_s * 1000)),
        }
        if self.settings.temperature is not None:
            kwargs["temperature"] = self.settings.temperature
        if self.settings.max_output_tokens is not None:
            kwargs["max_output_tokens"] = self.settings.max_output_tokens
        if system:
            kwargs["system_instruction"] = system
        if schema is not None:
            kwargs["response_mime_type"] = "application/json"
            kwargs["response_schema"] = schema
        return types.GenerateContentConfig(**kwargs)

    def _call(self, prompt: str, *, system: Optional[str], schema):
        usage = self.usage.role(self.role)
        usage.calls += 1
        last_error = "unknown error"

        for attempt in range(1, self.retry.max_attempts + 1):
            usage.attempts += 1
            if attempt > 1:
                usage.retries += 1

            try:
                response = self._client.models.generate_content(
                    model=self.settings.model,
                    contents=prompt,
                    config=self._config(system, schema),
                )
                self._record_tokens(usage, response)
                return self._parse(response, schema)
            except _MalformedOutput as exc:
                retryable, last_error, last_code = True, str(exc), None
            except Exception as exc:  # the SDK raises many exception types
                retryable, description = classify_exception(exc)
                last_error = f"{description}: {exc}"
                last_code = getattr(exc, "code", None)

            if not retryable:
                usage.failures += 1
                hint = ""
                if last_code == 404:
                    hint = (f" -> the model {self.model!r} is not available for this API key. "
                            f"Set gemini.{self.role}.model in evaluation/config.yaml or "
                            f"EVAL_{self.role.upper()}_MODEL in .env.")
                raise GeminiError(
                    f"Gemini ({self.role}, {self.model}) failed permanently: {last_error}{hint}",
                    retryable=False,
                    attempts=attempt,
                )

            if attempt < self.retry.max_attempts:
                delay = backoff_delay(attempt, self.retry, self._rng)
                logger.warning(
                    "Gemini %s call failed (attempt %d/%d): %s. Retrying in %.1fs",
                    self.role, attempt, self.retry.max_attempts, last_error, delay,
                )
                self._sleep(delay)

        usage.failures += 1
        raise GeminiError(
            f"Gemini ({self.role}, {self.model}) still failing after "
            f"{self.retry.max_attempts} attempts: {last_error}",
            retryable=True,
            attempts=self.retry.max_attempts,
        )

    @staticmethod
    def _record_tokens(usage: RoleUsage, response: Any) -> None:
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return
        usage.prompt_tokens += getattr(meta, "prompt_token_count", 0) or 0
        usage.output_tokens += getattr(meta, "candidates_token_count", 0) or 0

    @staticmethod
    def _parse(response: Any, schema):
        text = getattr(response, "text", None)
        if schema is None:
            if not text or not text.strip():
                raise _MalformedOutput("empty response")
            return text.strip()

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, schema):
            return parsed
        try:
            data = parsed if isinstance(parsed, dict) else json.loads(text or "")
            return schema.model_validate(data)
        except (json.JSONDecodeError, ValidationError, TypeError) as exc:
            raise _MalformedOutput(f"invalid structured output: {exc}") from exc


class _MalformedOutput(Exception):
    pass
