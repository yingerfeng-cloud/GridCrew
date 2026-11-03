"""Retain actual pre-business SDK client observations in their same process epoch."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from gridcrew_application import InvalidMutation


class NativeBootstrapClients:
    """Metadata observation only; no client creation, request, or qualification."""

    def __init__(self, journal: Any) -> None:
        self._journal = journal
        self._pid, self._uid = os.getpid(), os.getuid()
        self._observed: list[dict[str, Any]] = []
        self._replayed = False

    def connected(self, identity: str, namespace: str) -> None:
        if (
            self._journal.phase != "bootstrap"
            or self._replayed
            or len(self._observed) >= 2
            or (os.getpid(), os.getuid()) != (self._pid, self._uid)
            or not identity
            or len(identity) > 512
            or not namespace
            or len(namespace) > 255
            or any(ord(c) < 32 for c in identity + namespace)
            or any(row["identity"] == identity for row in self._observed)
        ):
            raise InvalidMutation("Two actual same-process bootstrap SDK connections required")
        row = dict(
            identity=identity,
            namespace=namespace,
            process_pid=self._pid,
            process_uid=self._uid,
            observed_at=datetime.now(UTC).isoformat(),
        )
        self._journal.emit_family("bootstrap", "runtime_native_client", row)
        self._observed.append(row)

    def replay_after_opening(self) -> None:
        if (
            self._journal.phase != "business"
            or self._replayed
            or len(self._observed) != 2
            or (os.getpid(), os.getuid()) != (self._pid, self._uid)
        ):
            raise InvalidMutation("Original complete bootstrap observations and opening required")
        self._replayed = True
        for row in self._observed:
            # Keep the original connection timestamp and native identity. The
            # bootstrap journal is retained separately; no observation is invented.
            self._journal.emit("runtime_native_client", dict(row))
