"""Synthetic users and conversations.

MILO has no user accounts: the only identity it knows is the Rasa sender ID,
and the frontend creates a new random sender ID for every conversation. A
"user" here is therefore a stable synthetic ID that groups conversations,
and each conversation gets its own fresh sender ID, exactly as in the app.

All IDs start with the configured prefix (default "evaluation_") and contain
the run ID, so test data is easy to recognise. Rasa's default tracker store
is in memory; restarting Rasa removes it. Nothing here deletes MILO data.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Dict

MAX_SENDER_ID_LENGTH = 128  # enforced by app.py


def _slug(value: str, limit: int) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:limit] or "x"


@dataclass(frozen=True)
class SyntheticUser:
    alias: str
    user_id: str


@dataclass
class UserManager:
    prefix: str
    run_id: str
    _users: Dict[str, SyntheticUser] = field(default_factory=dict)
    _counters: Dict[str, int] = field(default_factory=dict)

    def user(self, scenario_id: str, alias: str) -> SyntheticUser:
        """The same (scenario, alias) always maps to the same user within a
        run; different aliases or scenarios never share a user."""
        key = f"{scenario_id}/{alias}"
        if key not in self._users:
            user_id = (
                f"{self.prefix}{_slug(self.run_id, 24)}_"
                f"{_slug(scenario_id, 40)}_{_slug(alias, 16)}"
            )
            self._users[key] = SyntheticUser(alias=alias, user_id=user_id)
        return self._users[key]

    def new_sender_id(self, user: SyntheticUser) -> str:
        """A fresh sender ID: a brand-new conversation for MILO."""
        count = self._counters.get(user.user_id, 0) + 1
        self._counters[user.user_id] = count
        sender_id = f"{user.user_id}_c{count}_{uuid.uuid4().hex[:8]}"
        return sender_id[-MAX_SENDER_ID_LENGTH:]

    def is_test_sender(self, sender_id: str) -> bool:
        return sender_id.startswith(self.prefix)
