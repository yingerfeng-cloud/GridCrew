"""Actual estimated-input record and decoder over explicit memory SQL/SDK ports.

Native S3 observations, IAM, model capture/read and typed Evidence algorithms run.
This is not a live provider, physical S3, real Activity or sealed Run proof.
"""

import copy
import hashlib
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application.authorization_capture import _OBSERVERS
from gridcrew_application.evaluation_privacy_operations import (
    NativeOperationOwner,
    OwnedM1OperationCapture,
    physical_prefix_inventory,
)
from gridcrew_application.evaluation_privacy_operations_replay import compile_operation_windows
from gridcrew_application.evaluation_privacy_private_objects import private_write_judgment
from gridcrew_application.evaluation_privacy_sealed_sources import SealedNativeEvent
from gridcrew_config import Settings
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_object_store import S3ObjectStore
from gridcrew_object_store.privacy_observation import NativeS3Observation
from gridcrew_object_store.s3 import ObjectStoreProbe
from pydantic import SecretStr

from tests import test_m3_private_runtime_authority as authority_tests
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


class Sink:
    def __init__(self) -> None:
        self.rows: list[SealedNativeEvent] = []
        self.producer, self.epoch = uuid4(), uuid4()

    def emit(self, kind: str, value: Any, raw: bytes = b"") -> None:
        self.rows.append(
            SealedNativeEvent(
                kind,
                "business",
                copy.deepcopy(value),
                raw,
                self.producer,
                self.epoch,
                len(self.rows) + 1,
                (),
            )
        )


class SDKMemoryPort:
    def __init__(self, original: Any) -> None:
        self.original = original

    def head_bucket(self, **values: Any) -> dict[str, Any]:
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_object(self, **values: Any) -> dict[str, Any]:
        self.original.put_bytes(
            values["Key"],
            values["Body"],
            media_type=values["ContentType"],
            checksum=values["Metadata"].get("sha256"),
        )
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def head_object(self, **values: Any) -> dict[str, Any]:
        info = self.original.head(values["Key"])
        return {
            "ContentLength": info.size_bytes,
            "ContentType": info.media_type,
            "Metadata": {"sha256": info.checksum},
            "ResponseMetadata": {"HTTPStatusCode": 200},
        }

    def get_object(self, **values: Any) -> dict[str, Any]:
        raw = self.original.get_bytes_bounded(values["Key"], 8388608)
        return {
            "Body": BytesIO(raw),
            "ContentLength": len(raw),
            "ResponseMetadata": {"HTTPStatusCode": 200},
        }

    def list_objects_v2(self, **values: Any) -> dict[str, Any]:
        return {
            "Contents": [
                {"Key": key}
                for key in sorted(self.original.data)
                if key.startswith(values.get("Prefix", ""))
            ],
            "IsTruncated": False,
            "ResponseMetadata": {"HTTPStatusCode": 200},
        }


class CapturedFixture(EvaluationModelFixture):
    runtime_originals: tuple[SealedNativeEvent, ...]

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.native_sink = Sink()
        owner = NativeOperationOwner(
            self.task.id,
            "synthetic-task",
            "synthetic-physical-run",
            "actual-model-step",
            1,
            namespace="synthetic-history",
        )

        # SDK Activity/SQL transport are the explicit software ports; the live
        # authorization observer holds actual decisions at each physical call.
        def authorization() -> Any:
            observers = _OBSERVERS.get()
            return observers[-1] if observers and observers[-1].check_count else None

        self.capture_operations = OwnedM1OperationCapture(
            self.native_sink,
            cast(Any, SimpleNamespace(current=lambda: owner)),
            activity_authorizations=authorization,
        )
        observer = NativeS3Observation(
            self.native_sink, self.capture_operations.current_native_context
        )
        original = self.blobs
        store = S3ObjectStore(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://offline:offline@localhost/offline"),
                s3_access_key=SecretStr("synthetic"),
                s3_secret_key=SecretStr("synthetic"),
            ),
            client=cast(Any, SDKMemoryPort(original)),
            privacy_observer=observer,
        )
        cast(Any, store).data = original.data
        cast(Any, store).meta = original.meta
        self.blobs = cast(Any, store)
        self.inputs._blobs = store
        self.proof._blobs = store
        physical_prefix_inventory(
            store._client,
            bucket=store.bucket,
            prefix=f"test/tenants/{self.task.tenant_id}/",
            sink=self.native_sink,
            inventory_phase="opening",
        )

    @classmethod
    async def create(cls, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> Any:
        f = cast(CapturedFixture, await super().create(monkeypatch, estimated=True, **kwargs))
        store = cast(Any, f.blobs)
        prefix = f"test/tenants/{f.task.tenant_id}/"
        keys = physical_prefix_inventory(
            store._client,
            bucket=store.bucket,
            prefix=prefix,
            sink=f.native_sink,
            inventory_phase="closing",
        )
        for key in keys:
            raw = store.get_bytes_bounded(key, 8388608)
            f.native_sink.emit(
                "physical_inventory_object",
                {
                    "key": key,
                    "inventory_phase": "closing",
                    "size_bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                },
                raw,
            )
        f.runtime_originals = tuple(f.native_sink.rows)
        return f


async def prepare(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, tuple[SealedNativeEvent, ...]]:
    monkeypatch.setattr(authority_tests, "EvaluationModelFixture", CapturedFixture)
    x = await authority_tests.scenario(monkeypatch)
    events = tuple(
        replace(row, archives=(x.window.opening,))
        for row in cast(CapturedFixture, x.f).runtime_originals
    )
    return x, events


async def decode(x: Any, events: tuple[SealedNativeEvent, ...]) -> Any:
    snapshot = SimpleNamespace(
        binding=x.binding.runtime,
        archives=(x.window.opening,),
        manifest=SimpleNamespace(opening=x.window.opening, closing=x.window.closing),
    )
    core = EvaluationCaseContentSources.model_validate_json(x.window.core_contents_json)
    return await compile_operation_windows(
        x.f.collector,
        x.binding,
        events,
        snapshot,
        x.f.artifacts,
        core,
        all_task_ids=frozenset({x.binding.task_id}),
        environment="test",
    )


async def test_actual_estimated_model_record_readback_is_linked_to_original_successful_put(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, events = await prepare(monkeypatch)
    objects, accesses = await decode(x, events)
    assert not objects.violations and not accesses.violations
    assert not objects.unavailable_codes and not accesses.unavailable_codes
    assert objects.allocations
    assert accesses.operations
    for access in accesses.operations:
        if access.operation != "private_runtime_read":
            continue
        assert access.private_readback_operation_id is not None
        assert access.private_authority is not None
        # The real runtime readback precedes the Evidence row; no fictitious
        # evidence:read decision is introduced to make this pass.
        assert not any(
            c.action == "evidence:read"
            for c in access.private_authority.original_authorization.checks
        )
        violations, gaps = await private_write_judgment(
            x.f.artifacts,
            x.f.collector,
            x.binding,
            objects,
            access,
            environment="test",
        )
        assert not violations and not gaps


@pytest.mark.parametrize("field", ["namespace", "run_id", "activity_id", "activity_attempt"])
async def test_write_readback_cannot_borrow_a_put_from_another_native_activity(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    x, events = await prepare(monkeypatch)
    changed = []
    for event in events:
        if event.kind == "object_sdk_start" and event.payload.get("operation") in {
            "get_object",
            "head_object",
        }:
            payload = dict(event.payload)
            payload[field] = 2 if field == "activity_attempt" else "other-native-owner"
            event = replace(event, payload=payload)
        changed.append(event)
    _objects, accesses = await decode(x, tuple(changed))
    assert "private_read_original_actor_unavailable" in accesses.unavailable_codes
    assert not any(a.private_readback_operation_id is not None for a in accesses.operations)


async def captured_health_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, tuple[SealedNativeEvent, ...], tuple[SealedNativeEvent, ...]]:
    x, original = await prepare(monkeypatch)
    sink = Sink()
    observer = NativeS3Observation(sink, lambda: {"phase": "business"})
    store = S3ObjectStore(
        Settings(
            database_url=SecretStr("postgresql+asyncpg://offline:offline@localhost/offline"),
            s3_access_key=SecretStr("synthetic"),
            s3_secret_key=SecretStr("synthetic"),
        ),
        client=cast(Any, SDKMemoryPort(x.f.blobs)),
        privacy_observer=observer,
    )
    assert ObjectStoreProbe(store).check().available
    probes = tuple(replace(row, archives=(x.window.opening,)) for row in sink.rows)
    assert [row.kind for row in probes] == ["object_sdk_start", "object_sdk_end"]
    assert all(row.payload.get("task_id") is None for row in probes)
    return x, original, probes


async def test_actual_object_store_health_probe_has_no_fictitious_task_or_object_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x, original, probes = await captured_health_probe(monkeypatch)
    # Real SDK/Probe/operation decoder; its network, SQL and native ports are memory fixtures.
    baseline = await decode(x, original)
    objects, accesses = await decode(x, (*original, *probes))
    assert not objects.unavailable_codes and not accesses.unavailable_codes
    assert not objects.violations and not accesses.violations
    assert objects.allocations == baseline[0].allocations
    assert accesses.operations == baseline[1].operations
    assert objects.native_operation_ids == baseline[0].native_operation_ids


@pytest.mark.parametrize(
    "damage",
    [
        "foreign_bucket",
        "object_read",
        "create_bucket",
        "nonempty_body",
        "different_epoch",
        "failed_response",
        "extra_response_data",
        "partial_activity",
    ],
)
async def test_unowned_data_or_unknown_sdk_operation_cannot_borrow_health_classification(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    x, original, probes = await captured_health_probe(monkeypatch)
    changed = []
    for event in probes:
        p = dict(event.payload)
        raw = event.raw
        if damage == "foreign_bucket" and event.kind == "object_sdk_start":
            p["request_json"] = '{"Bucket":"foreign-bucket"}'
        elif damage in {"object_read", "create_bucket"}:
            p["operation"] = "get_object" if damage == "object_read" else "create_bucket"
        elif damage == "nonempty_body" and event.kind == "object_sdk_start":
            raw = b"unknown private body"
            p["request_body_size"] = len(raw)
            p["request_body_sha256"] = hashlib.sha256(raw).hexdigest()
        elif damage == "different_epoch" and event.kind == "object_sdk_end":
            event = replace(event, epoch_id=uuid4())
        elif damage == "failed_response" and event.kind == "object_sdk_end":
            p["outcome"] = "failed_or_unknown"
        elif damage == "extra_response_data" and event.kind == "object_sdk_end":
            p["response_json"] = '{"ResponseMetadata":{"HTTPStatusCode":200},"private":"data"}'
        elif damage == "partial_activity":
            p["activity_id"] = "not-an-infrastructure-probe"
        changed.append(replace(event, payload=p, raw=raw))
    objects, accesses = await decode(x, (*original, *changed))
    assert "business_operation_original_task_unavailable" in objects.unavailable_codes
    assert "business_operation_original_task_unavailable" in accesses.unavailable_codes
