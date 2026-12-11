"""Canonical project-scoped keys for logical imaging sessions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple


Pair = Tuple[str, str]


@dataclass(frozen=True, order=True)
class SessionKey:
    """Identify one logical session without relying on an ingest job ID.

    Labels are normalized only by trimming surrounding whitespace. Legacy
    inventory discovery can encounter non-BIDS folder annotations, so this key
    does not impose the stricter new-upload label rules; path separators and
    empty labels are always rejected.
    """

    project_id: str
    subject: str
    session: str

    def __post_init__(self) -> None:
        for name in ("project_id", "subject", "session"):
            value = str(getattr(self, name)).strip()
            if not value:
                raise ValueError(f"SessionKey {name} must not be empty")
            if any(token in value for token in ("/", "\\", "\x00")):
                raise ValueError(f"SessionKey {name} contains a path separator")
            object.__setattr__(self, name, value)

    @classmethod
    def from_pair(cls, project: Any, pair: Pair) -> "SessionKey":
        """Compatibility constructor from a legacy ``(subject, session)`` pair."""

        if len(pair) != 2:
            raise ValueError("A session pair must contain subject and session")
        project_id = str(getattr(project, "id", project))
        return cls(project_id, str(pair[0]), str(pair[1]))

    @property
    def pair(self) -> Pair:
        """Return the legacy active-project ``(subject, session)`` representation."""

        return (self.subject, self.session)

    def as_tuple(self) -> Tuple[str, str, str]:
        return (self.project_id, self.subject, self.session)

    def __str__(self) -> str:
        return f"{self.project_id}/{self.subject}/{self.session}"
