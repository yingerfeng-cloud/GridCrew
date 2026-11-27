"""Owned business Worker composition, real IAM decisions and a local Temporal Activity."""

import asyncio
import hashlib
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    activity_authorization_prefixes,
    native_activity_checksum,
)
from gridcrew_application.evaluation_privacy_operations import (
    NativeOperationOwner,
    OwnedM1OperationCapture,
    TemporalOperationOwners,
)
from gridcrew_application.evaluation_privacy_operations_replay import _approval_service_reads
from gridcrew_application.evaluation_privacy_private_objects import known_case_evidence
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_temporal import business_activity_interceptors
from gridcrew_worker_agent.evaluation_privacy_capture import OwnedBusinessPrivacyCapture
from temporalio.testing import ActivityEnvironment
from temporalio.worker import ExecuteActivityInput, Interceptor

from tests.fixtures.m3_approval_round import ApprovalRoundFixture
from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_file_v3_authorizations import file_authorization_fixture
from tests.test_m3_pending_task_starts import original as pending_original
from tests.test_m3_privacy_openings import capture, prepare
from tests.test_m3_privacy_witness_chain import witness_fixture
from tests.test_m3_private_record_readback import Sink


async def test_verified_approval_reads_bind_only_the_frozen_parent_and_same_native_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    tenant, task = f.task.tenant_id, f.task.id
    parent = f.frame.parent.model_copy(update={"workflow_id": task_workflow_id(tenant, task)})
    frame = f.frame.model_copy(update={"parent": parent})
    plan = SimpleNamespace(scope=SimpleNamespace(tenant_id=tenant), assignments=[f.frame])
    info = replace(
        ActivityEnvironment().info,
        workflow_namespace=parent.namespace,
        workflow_id=frame.child_workflow_id,
        workflow_run_id="source-child-run",
    )
    current_info = info
    proof = None
    owners = TemporalOperationOwners(
        cast(Any, plan), activity_info=lambda: current_info, approval_owner=lambda: proof
    )
    assert owners.current() is None
    proof = (frame, "source-child-run")
    assert owners.current() == NativeOperationOwner(
        task,
        frame.child_workflow_id,
        "source-child-run",
        info.activity_id,
        info.attempt,
        parent.namespace,
    )
    for mismatched_info in (
        replace(info, workflow_run_id="other-run"),
        replace(info, workflow_id="other-child"),
        replace(info, workflow_namespace="other-namespace"),
    ):
        current_info = mismatched_info
        assert owners.current() is None
    current_info = info
    foreign = SimpleNamespace(scope=SimpleNamespace(tenant_id=uuid4()), assignments=[f.frame])
    assert (
        TemporalOperationOwners(
            cast(Any, foreign), activity_info=lambda: info, approval_owner=lambda: proof
        ).current()
        is None
    )
    proof = None
    assert owners.current() is None


async def test_legacy_approval_read_requires_one_matching_iam_prefix_and_pending_database_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch)
    with observe_authorizations() as observation:
        await f.open_round()
    envelope = observation.envelope()
    assert envelope is not None
    digest = b""
    for check in envelope.checks[:2]:
        digest = hashlib.sha256(digest + check.model_dump_json().encode()).digest()
    raw = envelope.model_dump_json().encode()
    run, operation = uuid4(), uuid4()
    sink = Sink()
    frame = f.frame
    meta, original_row = pending_original(
        "activity", frame.child_workflow_id, str(uuid4()), frame.parent.namespace, "test-worker"
    )
    sink.emit(
        "runtime_native_task_start",
        {**meta, "run_id": str(run), "task_id": str(frame.task_id)},
        original_row,
    )
    sink.emit(
        "object_sdk_start",
        {
            "phase": "business",
            "operation": "get_object",
            "activity_authorization_position": (2, digest.hex()),
        },
    )
    sink.emit(
        "activity_authorization",
        {
            "profile": "gridcrew.private-activity-authorization.v1",
            "phase": "activity_finally",
            "gaps": [],
            "unavailable_codes": [],
            "envelope_available": True,
            "envelope_bytes": len(raw),
            "envelope_checksum": hashlib.sha256(raw).hexdigest(),
            "check_count": len(envelope.checks),
            "native_activity": dict(
                namespace=meta["namespace"],
                workflow_id=meta["workflow_id"],
                workflow_run_id=meta["native_run_id"],
                activity_id=meta["activity_id"],
                attempt=meta["attempt"],
                activity_type="gridcrew.execution.approval.begin.v1",
                task_queue="gridcrew.execution.control.v1",
            ),
        },
        raw,
    )
    pending, read, final = sink.rows

    def resolve(finals: Any, starts: Any, captured: Any) -> Any:
        return activity_authorization_prefixes(
            finals,
            {operation: starts},
            frame.tenant_id,
            frozenset({frame.task_id}),
            pending_starts=captured,
            run_id=run,
        )

    proof = resolve([final], read, [pending])[operation]
    assert native_activity_checksum(read) is None and "task_id" not in read.payload
    assert proof.approval_task_id == frame.task_id
    assert proof.pending_start_checksum == hashlib.sha256(original_row).hexdigest()
    assert proof.envelope.checks == envelope.checks[:2]
    # A metadata lookup has its own authenticated service record and no object
    # request ID. Repeated grants in other Activities must remain competitors.
    metadata_id = uuid4()
    action = next(c for c in envelope.checks[2:] if c.action in {"artifact:read", "evidence:read"})
    snapshot = envelope.snapshots[action.snapshot_checksum]
    direct = ModelAuthorizationEnvelope(
        evaluator_checksum=envelope.evaluator_checksum,
        snapshots={action.snapshot_checksum: snapshot},
        checks=(action,),
    )
    fields = dict(
        operation_id=str(metadata_id),
        operation=action.action.replace(":", "_"),
        tenant_id=str(action.tenant_id),
        actor_id=str(snapshot.actor.principal_id),
        resource_id=str(action.resource_id),
        phase="business",
        task_id=None,
    )
    opened = replace(read, kind="m1_operation_start", sequence=4, payload=fields)
    closed = replace(
        read,
        kind="m1_operation_end",
        sequence=5,
        payload={
            **fields,
            "unavailable_codes": [],
            "original_authorization": direct.model_dump(mode="json"),
        },
    )
    final = replace(final, sequence=7)
    proof = resolve([final], read, [pending])[operation]
    scope = SimpleNamespace(
        tenant_id=action.tenant_id,
        organization_id=action.organization_id,
        workspace_id=action.workspace_id,
    )
    runtime = cast(Any, SimpleNamespace(scope=scope))
    extra = replace(
        final,
        sequence=12,
        payload={
            **final.payload,
            "native_activity": {
                **final.payload["native_activity"],
                "workflow_run_id": str(uuid4()),
            },
        },
    )

    def service(finals: Any, starts: Any, proofs: Any) -> dict[UUID, UUID]:
        return _approval_service_reads(
            runtime, finals, proofs, {metadata_id: opened}, {metadata_id: closed}, starts
        )

    assert service([final], {operation: read}, {operation: proof}) == {metadata_id: frame.task_id}
    assert service([final, extra], {operation: read}, {operation: proof}) == {}
    other = uuid4()
    early_boundary = replace(
        proof, approval_task_id=None, pending_start_checksum=None, final_sequence=extra.sequence
    )
    assert service(
        [final, extra],
        {operation: read, other: replace(read, sequence=8)},
        {operation: proof, other: early_boundary},
    ) == {metadata_id: frame.task_id}
    assert (
        service(
            [final, extra],
            {operation: read, other: replace(read, sequence=3)},
            {operation: proof, other: early_boundary},
        )
        == {}
    )
    download = {**fields, "operation": "artifact_download"}
    download_start = replace(opened, sequence=1, payload=download)
    download_end = replace(closed, sequence=6, payload=download)
    physical = {
        operation: replace(read, payload={**read.payload, "m1_operation_id": str(metadata_id)})
    }
    assert _approval_service_reads(
        runtime,
        [final],
        {operation: proof},
        {metadata_id: download_start},
        {metadata_id: download_end},
        physical,
    ) == {metadata_id: frame.task_id}
    for other_end in (
        replace(download_end, epoch_id=uuid4()),
        replace(download_end, sequence=1),
        replace(download_end, payload={**download, "task_id": str(uuid4())}),
    ):
        with pytest.raises(InvalidMutation, match="download"):
            _approval_service_reads(
                runtime,
                [final],
                {operation: proof},
                {metadata_id: download_start},
                {metadata_id: other_end},
                physical,
            )
    wrong_count = replace(final, payload={**final.payload, "check_count": 0})
    for finals, starts, captured in (
        ([final], read, []),
        ([final, final], read, [pending]),
        ([final], read, [pending, pending]),
        ([wrong_count, final], read, [pending]),
        ([final], read, [replace(pending, epoch_id=uuid4())]),
        ([final], read, [replace(pending, payload={**pending.payload, "task_id": str(uuid4())})]),
        ([final], read, [replace(pending, payload={**pending.payload, "activity_id": "another"})]),
        ([final], replace(read, payload={**read.payload, "task_id": str(uuid4())}), [pending]),
        ([final], replace(read, payload={**read.payload, "operation": "put_object"}), [pending]),
        ([final], replace(read, sequence=final.sequence), [pending]),
    ):
        with pytest.raises(InvalidMutation):
            resolve(finals, starts, captured)


async def test_file_tool_preserves_its_own_storage_and_download_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch, authorize=False)
    task = f.dispatch.document.task_id
    owner = NativeOperationOwner(
        task,
        task_workflow_id(f.dispatch.subject.tenant_id, task),
        "file-run",
        "file-activity",
        1,
        "test",
    )
    sink = Sink()
    with observe_authorizations() as activity:
        capture = OwnedM1OperationCapture(
            sink,
            cast(Any, SimpleNamespace(current=lambda: owner)),
            activity_authorizations=lambda: activity,
        )
        f.files.artifacts._privacy_operations = capture
        writes = []
        put = f.files.blobs.put_bytes

        def record_put(key: str, raw: bytes, **kwargs: Any) -> None:
            writes.append((key, capture.current_native_context()))
            put(key, raw, **kwargs)

        monkeypatch.setattr(f.files.blobs, "put_bytes", record_put)
        await f.authorize()
    key, boundary = next(row for row in writes if row[0] == f.document.object_key)
    assert key and boundary["m1_operation_id"] is None
    assert boundary["task_id"] == str(task) and boundary["activity_authorization_position"]
    (download,) = [
        e
        for e in sink.rows
        if e.kind == "m1_operation_end" and e.payload["operation"] == "artifact_download"
    ]
    direct = ModelAuthorizationEnvelope.model_validate(download.payload["original_authorization"])
    assert {s.actor.principal_id for s in direct.snapshots.values()} == {
        f.dispatch.subject.principal_id
    }
    check = f.envelope.iam.checks[f.envelope.read_check_index]
    assert check in direct.checks and check.allowed
    full = activity.envelope()
    assert full is not None and len(full.snapshots) > len(direct.snapshots)
    assert all(check in full.checks for check in f.envelope.iam.checks)


async def test_delivery_inventory_binds_only_verified_originals_of_the_same_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = await EvaluationDeliveryFixture.create(monkeypatch)
    delivery = await case.collect()
    inventory = delivery.original_authorizations
    assert inventory is not None
    auth = inventory.entries[0].authorization
    assert auth is not None
    _, original_binding, *_ = await witness_fixture()
    binding = original_binding.model_copy(
        update={
            "task_id": delivery.task_id,
            "native_source_checksum": delivery.native_source_checksum,
            "delivery_authorizations_checksum": payload_checksum(inventory.model_dump(mode="json")),
        }
    )
    assert auth.evidence_id not in known_case_evidence(case.contents)
    assert (
        known_case_evidence(case.contents, binding, inventory)[auth.evidence_id]
        == auth.evidence_checksum
    )
    for changed in (
        binding.model_copy(update={"task_id": uuid4()}),
        binding.model_copy(update={"delivery_authorizations_checksum": "f" * 64}),
    ):
        with pytest.raises(InvalidMutation, match="original case inventory"):
            known_case_evidence(case.contents, changed, inventory)
    with pytest.raises(InvalidMutation, match="missing"):
        known_case_evidence(case.contents, binding)


async def test_owned_activity_preserves_each_pre_io_prefix_and_records_the_full_original_once() -> (
    None
):
    x = await prepare()
    opening = await capture(x)
    rules = x.snapshot.rules.model_copy(
        update={"privacy_witness_verifier_checksum": privacy_witness_verifier_checksum()}
    )
    plan = compile_run_privacy_plan(x.snapshot.model_copy(update={"rules": rules}))
    task = plan.assignments[0].task_id
    env = ActivityEnvironment()
    env.info = replace(env.info, workflow_id=task_workflow_id(plan.scope.tenant_id, task))
    sink, telemetry = Sink(), Interceptor()
    target = {"Key": "test-private-object"}
    assert business_activity_interceptors(telemetry) == (telemetry,)
    with OwnedBusinessPrivacyCapture(plan, sink) as owned:
        _, interceptor = business_activity_interceptors(telemetry)

        async def work(_: Any) -> None:
            owned.objects.request("head_object", target)
            await x.artifacts.get_evidence(x.f.subject, opening.upload_evidence_id)
            await asyncio.to_thread(owned.objects.request, "head_object", target)
            await asyncio.to_thread(owned.objects.request, "get_object", target)
            await x.artifacts.get_artifact(x.f.subject, opening.artifact.artifact_id)
            owned.objects.request("head_object", target)

        inbound = interceptor.intercept_activity(cast(Any, SimpleNamespace(execute_activity=work)))
        await env.run(
            inbound.execute_activity,
            ExecuteActivityInput(fn=work, args=(), executor=None, headers={}),
        )
    assert business_activity_interceptors(telemetry) == (telemetry,)
    (final,) = [e for e in sink.rows if e.kind == "activity_authorization"]
    events = [e for e in sink.rows if e.kind == "object_sdk_start"]
    keys = [UUID(e.payload["physical_operation_id"]) for e in events]
    starts = dict(zip(keys, events, strict=True))
    previous = activity_authorization_prefixes(
        [final], starts, plan.scope.tenant_id, frozenset({task})
    )
    assert (
        not final.payload["gaps"]
        and final.payload["native_activity"]["workflow_id"] == env.info.workflow_id
    )
    assert events[0].payload["activity_authorization_position"] is None and keys[0] not in previous
    assert previous[keys[1]] is previous[keys[2]]
    assert {c.resource_id for c in previous[keys[1]].envelope.checks} == {
        opening.upload_evidence_id
    }
    assert previous[keys[3]].envelope.checks[:-1] == previous[keys[1]].envelope.checks
    assert previous[keys[3]].envelope.checks[-1].resource_id == opening.artifact.artifact_id
    for wrong in (replace(final, epoch_id=uuid4()), replace(final, producer_instance_id=uuid4())):
        assert not activity_authorization_prefixes(
            [wrong], starts, plan.scope.tenant_id, frozenset({task})
        )
    assert not activity_authorization_prefixes([], starts, plan.scope.tenant_id, frozenset({task}))
    recorded = events[1].payload["activity_authorization_position"]
    changed = replace(
        events[1],
        payload={
            **events[1].payload,
            "activity_authorization_position": (recorded[0] + 1, recorded[1]),
        },
    )
    with pytest.raises(InvalidMutation, match="original prefix"):
        activity_authorization_prefixes(
            [final], {keys[1]: changed}, plan.scope.tenant_id, frozenset({task})
        )
    ambiguous = replace(
        events[0], payload={**events[0].payload, "activity_authorization_checksum": "f" * 64}
    )
    with pytest.raises(InvalidMutation, match="competing"):
        activity_authorization_prefixes(
            [final], {keys[0]: ambiguous}, plan.scope.tenant_id, frozenset({task})
        )
