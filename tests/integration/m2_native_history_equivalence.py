"""Exact native event equality, separate from raw archive-file integrity.

SDK WorkflowHistory.to_json() uses MessageToJson without sorted map keys. Keep
the original file SHA check, then compare every complete protobuf event and
deterministic protobuf bytes, never an event subset or redacted projection.
"""

from __future__ import annotations

import hashlib

from temporalio.api.history.v1 import History
from temporalio.client import WorkflowHistory


def assert_exact_original_history(restored: WorkflowHistory, original: WorkflowHistory) -> str:
    assert restored.workflow_id == original.workflow_id
    assert list(restored.events) == list(original.events), "original native History differs"
    serialized = History(events=restored.events).SerializeToString(deterministic=True)
    assert serialized == History(events=original.events).SerializeToString(deterministic=True)
    return hashlib.sha256(serialized).hexdigest()
