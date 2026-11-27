"""Actual estimated-input record and decoder over explicit memory SQL/SDK ports.

Native S3 observations, IAM, model capture/read and typed Evidence algorithms run.
This is not a live provider, physical S3, real Activity or sealed Run proof.
"""

import asyncio
import copy
import hashlib
from contextvars import Context
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationSnapshot, InvalidMutation
from gridcrew_application.authorization_capture import _OBSERVERS, observe_authorizations
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    activity_authorization_prefixes,
)
from gridcrew_application.evaluation_privacy_operations import (
    NativeOperationOwner,
    OwnedM1OperationCapture,
    install_m1_capture,
    physical_prefix_inventory,
)
from gridcrew_application.evaluation_privacy_operations_replay import compile_operation_windows
from gridcrew_application.evaluation_privacy_private_objects import private_write_judgment
from gridcrew_application.evaluation_privacy_sealed_sources import SealedNativeEvent
from gridcrew_application.tasks import task_workflow_id
from gridcrew_config import Settings
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_object_store import S3ObjectStore
from gridcrew_object_store.privacy_observation import NativeS3Observation
from gridcrew_object_store.s3 import ObjectStoreProbe
from gridcrew_persistence import model_observation_documents
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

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
    include_delivery = False

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.native_sink = Sink()
        self.owner = NativeOperationOwner(
            self.task.id,
            task_workflow_id(self.task.tenant_id, self.task.id),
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
            cast(Any, SimpleNamespace(current=lambda: self.owner)),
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
        if f.include_delivery:
            # A different Temporal Activity starts with independent task-local observers.
            owner = f.owner
            f.owner = replace(owner, activity_id="delivery")
            with monkeypatch.context() as worker:
                worker.setattr(f, "reading", False)
                await asyncio.create_task(f.read_for_delivery(), context=Context())
            f.owner = owner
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
        f.finish_activity()
        f.runtime_originals = tuple(f.native_sink.rows)
        return f

    async def read_for_delivery(self) -> None:
        binding = self.prepared.input_binding
        assert binding is not None
        with observe_authorizations():
            assert (
                await self.inputs.read_messages(
                    cast(AsyncSession, self),
                    self.prepared.request,
                    self.claim,
                    self.prepared.target,
                    binding,
                )
                == self.prepared.messages_json
            )
            self.finish_activity()

    def finish_activity(self) -> None:
        observed = _OBSERVERS.get()[-1]
        envelope = observed.envelope()
        assert envelope is not None
        raw = envelope.model_dump_json().encode()
        self.native_sink.emit(
            "activity_authorization",
            {
                "profile": "gridcrew.private-activity-authorization.v1",
                "phase": "activity_finally",
                "native_activity": {
                    "namespace": self.owner.namespace,
                    "workflow_id": self.owner.workflow_id,
                    "workflow_run_id": self.owner.run_id,
                    "activity_id": self.owner.activity_id,
                    "attempt": self.owner.attempt,
                },
                "envelope_available": True,
                "check_count": len(envelope.checks),
                "envelope_bytes": len(raw),
                "envelope_checksum": hashlib.sha256(raw).hexdigest(),
                "unavailable_codes": [],
                "gaps": [],
            },
            raw,
        )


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
        manifest=SimpleNamespace(opening=x.window.opening, closing=x.window.closing, indexes=()),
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
    prefixes = activity_authorization_prefixes(
        [event for event in events if event.kind == "activity_authorization"],
        {
            UUID(event.payload["physical_operation_id"]): event
            for event in events
            if event.kind == "object_sdk_start"
        },
        x.binding.runtime.scope.tenant_id,
        frozenset({x.binding.task_id}),
    )
    read_paths = set()
    for access in accesses.operations:
        if access.operation != "private_runtime_read":
            continue
        assert access.private_authority is not None
        prefix = prefixes[access.operation_id]
        assert (
            access.private_authority.original_authorization is None
            and access.original_authorization is None
        )
        assert access.private_authority.activity_authorization_position == prefix.position
        exact_read = any(
            c.action == "evidence:read"
            and c.resource_id == access.resource_id
            and c.resource_type == "evidence"
            and c.workspace_id == access.scope.workspace_id
            and c.allowed
            for c in prefix.envelope.checks
        )
        if access.private_readback_operation_id is None:
            assert exact_read
            read_paths.add("existing_evidence")
        else:
            assert not exact_read
            read_paths.add("initial_put_readback")
        violations, gaps = await private_write_judgment(
            x.f.artifacts,
            x.f.collector,
            x.binding,
            objects,
            access,
            environment="test",
            activity_prefixes=prefixes,
        )
        assert not violations and not gaps
        assert await private_write_judgment(
            x.f.artifacts, x.f.collector, x.binding, objects, access, environment="test"
        ) == (set(), {"private_runtime_original_authority_unavailable"})
        changed = access.model_copy(update={"native_activity_checksum": "f" * 64})
        with pytest.raises(InvalidMutation, match="original Activity"):
            await private_write_judgment(
                x.f.artifacts,
                x.f.collector,
                x.binding,
                objects,
                changed,
                environment="test",
                activity_prefixes=prefixes,
            )
    assert read_paths == {"initial_put_readback", "existing_evidence"}


async def test_next_activity_reads_verified_input_using_its_own_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(CapturedFixture, "include_delivery", True)
    x, events = await prepare(monkeypatch)
    f = cast(CapturedFixture, x.f)
    binding = f.prepared.input_binding
    assert binding is not None
    reads = {
        UUID(e.payload["physical_operation_id"]): e.payload["operation"]
        for e in events
        if e.kind == "object_sdk_start" and e.payload.get("activity_id") == "delivery"
    }
    assert sorted(reads.values()) == ["get_object", "head_object"]
    objects, accesses = await decode(x, events)
    assert not objects.violations and not accesses.violations and not accesses.unavailable_codes
    independently_read = [a for a in accesses.operations if a.operation_id in reads]
    assert len(independently_read) == 2
    for access in independently_read:
        assert access.resource_id == binding.evidence_id
        assert access.actor_id == f.collector.principal_id
        assert access.private_authority and access.private_authority.activity_authorization_position
        assert access.private_readback_operation_id is None


async def test_interleaved_response_reads_keep_their_own_grants_and_reject_missing_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    second_id = uuid4()

    async def read_as_two_services(f: CapturedFixture) -> None:
        second = replace(f.collector, principal_id=second_id)
        subjects = (f.collector, second)
        with (
            monkeypatch.context() as scoped,
            install_m1_capture(f.capture_operations),
            observe_authorizations(),
        ):
            scoped.setattr(f, "reading", True)
            original_load = f.load

            async def load(**kwargs: Any) -> AuthorizationSnapshot:
                snapshot = await original_load(**kwargs)
                return replace(
                    snapshot, context=replace(snapshot.context, principal_id=kwargs["principal_id"])
                )

            scoped.setattr(f, "load", load)
            for subject in subjects:
                await f.tasks.get_task(subject, f.task.id)
                evidence = await f.artifacts.get_evidence(subject, f.receipt.evidence_ids[0])
            # Put both actors' positive decisions in the same Activity before either HEAD.
            # Both reads must retain their own decision even across the two thread hops.
            barrier = asyncio.Barrier(2)
            original_read = model_observation_documents.read_model_bytes

            async def interleaved(*args: Any, **kwargs: Any) -> bytes:
                await asyncio.wait_for(barrier.wait(), timeout=5)
                return await original_read(*args, **kwargs)

            scoped.setattr(model_observation_documents, "read_model_bytes", interleaved)
            results = await asyncio.gather(
                *(
                    model_observation_documents.read_observation_bytes(
                        f.blobs, f.reader_authorization, subject, evidence
                    )
                    for subject in subjects
                )
            )
            assert results == [f.body, f.body]
            f.finish_activity()

    monkeypatch.setattr(CapturedFixture, "include_delivery", True)
    monkeypatch.setattr(CapturedFixture, "read_for_delivery", read_as_two_services)
    x, events = await prepare(monkeypatch)
    objects, accesses = await decode(x, events)
    assert not accesses.violations and not accesses.unavailable_codes
    starts = {
        UUID(e.payload["physical_operation_id"]): e
        for e in events
        if e.kind == "object_sdk_start" and e.payload["activity_id"] == "delivery"
    }
    prefixes = activity_authorization_prefixes(
        [e for e in events if e.kind == "activity_authorization"],
        starts,
        x.binding.runtime.scope.tenant_id,
        frozenset({x.binding.task_id}),
    )
    reads = [a for a in accesses.operations if a.operation_id in starts]
    assert len(starts) == len(reads) == 4
    assert {(a.actor_id, a.private_method) for a in reads} == {
        (actor, method)
        for actor in (x.f.collector.principal_id, second_id)
        for method in ("head_object", "get_object")
    }
    for access in reads:
        marker = starts[access.operation_id].payload["private_evidence_read"]
        assert marker["actor_id"] == str(access.actor_id)
        assert (
            marker["first_check"]
            <= marker["last_check"]
            <= prefixes[access.operation_id].position[0]
        )
        assert await private_write_judgment(
            x.f.artifacts,
            x.f.collector,
            x.binding,
            objects,
            access,
            environment="test",
            activity_prefixes=prefixes,
        ) == (set(), set())
    for damage in ("remove", "actor", "number", "digest", "one_end"):
        altered = []
        for e in events:
            p = dict(e.payload)
            if p.get("activity_id") == "delivery" and "private_evidence_read" in p:
                marker = dict(p["private_evidence_read"])
                if damage == "remove" or (damage == "one_end" and e.kind == "object_sdk_end"):
                    del p["private_evidence_read"]
                elif damage == "actor":
                    marker["actor_id"] = str(
                        second_id
                        if marker["actor_id"] != str(second_id)
                        else x.f.collector.principal_id
                    )
                elif damage == "number":
                    marker["last_check"] = p["activity_authorization_position"][0] + 1
                elif damage == "digest":
                    marker["check_sha256"] = "0" * 64
                if "private_evidence_read" in p:
                    p["private_evidence_read"] = marker
                e = replace(e, payload=p)
            altered.append(e)
        _, damaged = await decode(x, tuple(altered))
        if damage == "remove":
            assert "private_read_original_actor_unavailable" in damaged.unavailable_codes
        else:
            assert "private_read_native_authorization_differs" in damaged.violations
        assert not any(a.operation_id in starts for a in damaged.operations)


@pytest.mark.parametrize("field", ["namespace", "run_id", "activity_id", "activity_attempt"])
@pytest.mark.parametrize("closed", [False, True])
async def test_write_readback_cannot_borrow_a_put_from_another_native_activity(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    closed: bool,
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
    if closed:
        final = events[-1]
        native_field = {"activity_attempt": "attempt", "run_id": "workflow_run_id"}.get(
            field, field
        )
        native = dict(final.payload["native_activity"])
        native[native_field] = 2 if field == "activity_attempt" else "other-native-owner"
        changed.append(
            replace(
                final,
                sequence=final.sequence + 1,
                payload={
                    **final.payload,
                    "native_activity": native,
                },
            )
        )
    _objects, accesses = await decode(x, tuple(changed))
    expected = (
        "private_read_original_actor_unavailable"
        if closed
        else "private_object_read_authority_unavailable"
    )
    assert expected in accesses.unavailable_codes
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
