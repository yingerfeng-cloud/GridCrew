"""Native parent observation around its normal pre-dispatch M1 opening uploads.

The existing ArtifactService still authorizes and executes each operation. This
only observes its existing S3 client, restoring it before the business begins.
No serialized list of allowed object names or privacy/execution grant is issued.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from gridcrew_application import InvalidMutation
from gridcrew_contracts.evaluation_privacy_runtime import RuntimePrivacyBinding
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_object_store import S3ObjectStore
from gridcrew_object_store.privacy_observation import NativeS3Observation, ObservedS3Client
from gridcrew_observability.privacy_control_object_io import MAX_BYTES, MAX_RECORDS, PROFILE


class NativeOpeningObjectCapture:
    """One private native observation, never a source/authorization capability."""

    def __init__(self, plan: EvaluationPrivacyPlan, archives: Any, namespace: str) -> None:
        plan = EvaluationPrivacyPlan.model_validate(plan.model_dump())
        if plan.window_id is None or not namespace:
            raise InvalidMutation("Original native opening plan/namespace required")
        self.binding = RuntimePrivacyBinding(
            scope=plan.scope,
            run_id=plan.run_id,
            snapshot_checksum=plan.snapshot_checksum,
            source_plan_checksum=plan.checksum,
            window_id=plan.window_id,
        ).model_dump(mode="json")
        self.namespace = namespace
        self.store = archives._artifacts._object_store
        if type(self.store) is not S3ObjectStore or isinstance(
            self.store._client, ObservedS3Client
        ):
            raise InvalidMutation("One original unobserved control-plane S3 store required")
        self.original = self.store._client
        self.observed = ObservedS3Client(
            self.original, NativeS3Observation(self, lambda: {"phase": "runtime_opening"})
        )
        self.rows: list[dict[str, Any]] = []
        self.bytes = 0
        self.active = self.closed = self.failed = False

    def emit(self, kind: str, payload: Any, raw: bytes = b"") -> None:
        if not self.active or type(raw) is not bytes or len(self.rows) >= MAX_RECORDS:
            raise InvalidMutation("Original active bounded parent I/O observation required")
        row = dict(
            kind=kind,
            payload={"phase": "runtime_opening", **dict(payload)},
            raw_base64=base64.b64encode(raw).decode(),
        )
        encoded = json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
        if self.bytes + len(encoded) > MAX_BYTES:
            raise InvalidMutation("Complete parent opening I/O exceeds its fixed bound")
        self.rows.append(row)
        self.bytes += len(encoded)

    def __enter__(self) -> NativeOpeningObjectCapture:
        if self.active or self.closed or self.store._client is not self.original:
            raise InvalidMutation("One original parent opening observation required")
        self.active = True
        self.store._client = self.observed
        return self

    def __exit__(self, error_type: Any, error: Any, traceback: Any) -> None:
        changed = self.store._client is not self.observed
        self.failed, self.closed, self.active = error_type is not None or changed, True, False
        if not changed:
            self.store._client = self.original
        if changed:
            raise InvalidMutation("Parent object client changed during opening observation")

    def original_record(self) -> tuple[dict[str, Any], bytes]:
        if not self.closed or self.active or self.failed or not self.rows:
            raise InvalidMutation("Successful complete original parent opening I/O required")
        raw = json.dumps(
            self.rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        if len(raw) > MAX_BYTES:
            raise InvalidMutation("Complete parent opening I/O exceeds its fixed bound")
        return dict(
            profile=PROFILE,
            binding=self.binding,
            namespace=self.namespace,
            native_collector_pid=os.getpid(),
            native_collector_uid=os.getuid(),
            ledger_sha256=hashlib.sha256(raw).hexdigest(),
            record_count=len(self.rows),
        ), raw
