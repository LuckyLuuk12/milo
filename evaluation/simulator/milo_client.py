"""Talks to MILO through its existing HTTP API.

flask mode (default): POST {base}/api/send_message {"message", "sender_id"}
    -> {"messages": [{"text", "buttons"?}], "error"?}   (app.py)
rasa mode:  POST {base}/webhooks/rest/webhook {"sender", "message"}
    -> [{"recipient_id", "text"?, "buttons"?}]          (Rasa REST channel)

Like the frontend, only connection errors are retried: after a timeout or
an HTTP error, MILO may already have processed the message, and sending it
again would change the conversation.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import requests

from ..config import MiloSettings


# Flask's 502 detail when nothing is listening at Rasa's address.
RASA_UNREACHABLE = ("newconnectionerror", "failed to establish a new connection",
                    "connecttimeouterror")


class MiloError(Exception):
    """A MILO request failed. kind: "milo" (MILO answered with an error),
    "timeout" or "infrastructure" (MILO not reachable)."""

    def __init__(self, message: str, *, kind: str, status_code: Optional[int] = None,
                 attempts: int = 1, latency_s: float = 0.0):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code
        self.attempts = attempts
        self.latency_s = latency_s


@dataclass
class MiloReply:
    messages: List[Dict[str, Any]]
    latency_s: float
    status_code: int
    attempts: int = 1
    error: Optional[str] = None  # error field Flask may add next to messages
    raw: Any = field(default=None, repr=False)

    @property
    def texts(self) -> List[str]:
        return [m.get("text", "") for m in self.messages if m.get("text")]


def normalise_rasa_messages(items: Any) -> List[Dict[str, Any]]:
    """Same shape as app.py's process_rasa_response, without its fallback."""
    messages: List[Dict[str, Any]] = []
    if not isinstance(items, list):
        return messages
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("text"):
            messages.append({"text": item["text"]})
        if item.get("buttons"):
            if messages:
                messages[-1]["buttons"] = item["buttons"]
            else:
                messages.append({"text": "", "buttons": item["buttons"]})
    return messages


class MiloClient:
    def __init__(
        self,
        settings: MiloSettings,
        session: Optional[requests.Session] = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.perf_counter,
    ):
        self.settings = settings
        self._session = session or requests.Session()
        self._sleep = sleep
        self._clock = clock

    @property
    def base_url(self) -> str:
        return self.settings.base_url.rstrip("/")

    def health(self) -> bool:
        """True if MILO (and, in flask mode, Rasa behind it) is reachable."""
        path = "/api/check_rasa" if self.settings.api_mode == "flask" else "/webhooks/rest/"
        try:
            response = self._session.get(f"{self.base_url}{path}", timeout=5)
            return response.ok
        except requests.RequestException:
            return False

    def send(self, sender_id: str, message: str) -> MiloReply:
        if self.settings.api_mode == "flask":
            url = f"{self.base_url}/api/send_message"
            payload = {"message": message, "sender_id": sender_id}
        else:
            url = f"{self.base_url}/webhooks/rest/webhook"
            payload = {"sender": sender_id, "message": message}

        attempts = 0
        while True:
            attempts += 1
            start = self._clock()
            try:
                response = self._session.post(
                    url, json=payload, timeout=self.settings.request_timeout_s
                )
            except requests.Timeout as exc:
                raise MiloError(
                    f"MILO did not answer within {self.settings.request_timeout_s}s",
                    kind="timeout", attempts=attempts, latency_s=self._clock() - start,
                ) from exc
            except requests.ConnectionError as exc:
                if attempts > self.settings.max_connection_retries:
                    raise MiloError(
                        f"Cannot reach MILO at {self.base_url}: {exc}",
                        kind="infrastructure", attempts=attempts,
                        latency_s=self._clock() - start,
                    ) from exc
                self._sleep(self.settings.retry_delay_s)
                continue

            latency = self._clock() - start
            return self._handle_response(response, latency, attempts)

    def _handle_response(self, response: requests.Response, latency: float,
                         attempts: int) -> MiloReply:
        try:
            body = response.json()
        except ValueError:
            body = None

        if self.settings.api_mode == "rasa":
            if not response.ok:
                raise MiloError(
                    f"Rasa answered HTTP {response.status_code}",
                    kind="milo", status_code=response.status_code,
                    attempts=attempts, latency_s=latency,
                )
            return MiloReply(normalise_rasa_messages(body), latency,
                             response.status_code, attempts, raw=body)

        # flask mode
        if not response.ok:
            detail = body.get("error") if isinstance(body, dict) else None
            # 502 = Flask could not get an answer from Rasa. When Rasa was too
            # slow (Flask's own read timeout), report it as a timeout.
            # When Rasa is down, MILO never saw the message: infrastructure.
            reason = str(detail or "").lower()
            if any(text in reason for text in RASA_UNREACHABLE):
                kind = "infrastructure"
            else:
                kind = "timeout" if "timed out" in reason else "milo"
            raise MiloError(
                f"MILO answered HTTP {response.status_code}: {detail or response.reason}",
                kind=kind, status_code=response.status_code,
                attempts=attempts, latency_s=latency,
            )
        if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
            raise MiloError(
                "MILO returned an unexpected response body",
                kind="milo", status_code=response.status_code,
                attempts=attempts, latency_s=latency,
            )
        return MiloReply(body["messages"], latency, response.status_code,
                         attempts, error=body.get("error"), raw=body)
