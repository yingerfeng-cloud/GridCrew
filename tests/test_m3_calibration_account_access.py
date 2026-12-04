"""Original store/codec reachability derivation with explicit SQL/IAM/blob ports.

These tests use synthetic responses and credentials, without a provider or database.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.model_calibration import CalibrationTaskRequest, CalibrationWire
from gridcrew_contracts.model_targets import ModelAccountAccessDocument
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration
from gridcrew_persistence.assembly_models import EmployeeEvaluationContext
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_calibration import SqlCalibrationStore, budget_operation_id
from gridcrew_persistence.model_calibration_access import SqlCalibrationAccountAccess
from gridcrew_persistence.model_calibration_models import (
    ModelCalibrationReceipt,
    ModelCalibrationRun,
    ModelCalibrationSend,
    ModelCalibrationStop,
)
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.models import ActivityOperation, AuditEvent, Evidence, OutboxEvent
from gridcrew_worker_agent import reference_main
from gridcrew_worker_agent.model_calibration import calibration_runtime
from gridcrew_worker_agent.reference_cognition import ReferenceCognitiveBindings
from gridcrew_worker_agent.reference_startup import ReferenceAgentStartupBindings

from tests.fixtures.m3_calibration import plan, send
from tests.test_m3_calibration_receipts import Blobs, Session
from tests.test_m3_calibration_sending import configured


class AccountSession(Session):
    def __init__(self) -> None:
        super().__init__()
        self.reservation = SimpleNamespace(sent_at=datetime.now(UTC), state="pending")
        self.evaluation_scopes: list[UUID] = []

    def add(self, row: Any) -> None:
        key: object
        if isinstance(row, Evidence | AuditEvent):
            key = row.id
        elif isinstance(row, OutboxEvent):
            key = row.event_id
        elif isinstance(row, ModelCalibrationReceipt | ModelCalibrationSend):
            key = (row.tenant_id, row.call_id)
        elif isinstance(row, ActivityOperation):
            key = (row.tenant_id, row.operation_id)
        else:
            key = (row.tenant_id, row.run_id)
        self.rows[type(row), key] = row

    async def scalar(self, query: Any) -> Any:
        assert query.column_descriptions[0]["entity"] is ModelBudgetReservation
        return self.reservation

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is EmployeeEvaluationContext:
            return self.evaluation_scopes
        assert query.column_descriptions[0]["entity"] is Evidence
        return [row for row in self.rows.values() if isinstance(row, Evidence)]


async def fixture(
    target: int = 0,
    *,
    response: str = "success",
    native_scope: AssetScopeContract | None = None,
    collector_id: UUID | None = None,
) -> tuple[Any, AccountSession, Any, Any, Any, Any, Any]:
    inventory = ModelTargetInventory(
        configured(), native_scope.tenant_id if native_scope else uuid4()
    )
    full = plan(binding_id=inventory.binding_id, tenant_id=inventory.tenant_id)
    p = full.model_copy(update={"tasks": (full.tasks[target],)})
    if native_scope is not None:
        assert native_scope.organization_id and native_scope.workspace_id and collector_id
        p = p.model_copy(
            update={
                "organization_id": native_scope.organization_id,
                "workspace_id": native_scope.workspace_id,
                "collector_principal_id": collector_id,
            }
        )
    context = ActorContext(
        p.collector_principal_id,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        p.tenant_id,
        p.collector_principal_id,
        organization_scope=frozenset({p.organization_id}),
        workspace_scope=frozenset({p.workspace_id}),
        correlation_id="software",
        trace_id="software",
    )
    switch = CalibrationSwitch(True, p.run_id, p.checksum)
    authority = SimpleNamespace(
        switch=switch,
        environment="test",
        capture=AsyncMock(return_value=context),
        require=AsyncMock(return_value=SimpleNamespace(collector=context)),
    )
    session, blobs = AccountSession(), Blobs()
    native = SimpleNamespace(verify=AsyncMock())
    store = SqlCalibrationStore(
        cast(Any, lambda: session),
        cast(Any, authority),
        native,
        blobs,
        encode_calibration_payload,
        observe_calibration,
    )
    cast(Any, store.admission).verify_operation = AsyncMock()  # Current SQL/IAM port.
    cast(Any, store)._current = AsyncMock()  # Input staging native/SQL port.
    session.add(
        ModelCalibrationRun(
            tenant_id=p.tenant_id,
            run_id=p.run_id,
            checksum=p.checksum,
            document=p.model_dump(mode="json"),
        )
    )
    operation = budget_operation_id(p, p.tasks[0].task_id)
    session.add(
        ActivityOperation(
            tenant_id=p.tenant_id,
            task_id=p.tasks[0].task_id,
            operation_id=operation,
            operation_type="model_calibration",
            target_type="task",
            target_id=p.tasks[0].task_id,
            request_hash=p.checksum,
        )
    )
    first = send(p)
    native.verify.return_value = first.native
    request = CalibrationTaskRequest(plan=p, task=p.tasks[0])
    await store.stage_input(request, first.probe, encode_calibration_payload(p, first.probe))
    first = replace(first, sent_at=datetime.now(UTC))
    session.add(
        ModelCalibrationSend(
            tenant_id=p.tenant_id,
            call_id=first.probe.call_id,
            run_id=p.run_id,
            task_id=first.probe.task_id,
            number=1,
            input_evidence_id=UUID(first.input_evidence_id),
            payload_checksum=first.payload_checksum,
            namespace=first.native.namespace,
            workflow_id=first.native.workflow_id,
            workflow_run_id=first.native.run_id,
            sent_at=first.sent_at,
            probe=first.probe.model_dump(mode="json"),
        )
    )
    body: dict[str, Any] = {
        "id": "software-completion",
        "object": "chat.completion",
        "model": request.task.target.model,
        "usage": {"prompt_tokens": 31, "completion_tokens": 5},
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": '{"ok":true}',
                },
            }
        ],
    }
    if response == "missing_usage":
        del body["usage"]
    elif response == "wrong_model":
        body["model"] = "wrong-model"
    elif response == "token_limit":
        body["usage"]["completion_tokens"] = 65
    elif response == "invalid":
        body = {}
    wire = CalibrationWire(
        datetime.now(UTC),
        json.dumps(body).encode(),
        200,
        "software-request" if response != "missing_request" else None,
        "timeout" if response == "timeout" else None,
    )
    await store.record(request, first, wire)
    writer = SqlCalibrationAccountAccess(store, inventory, enabled=True)
    return p, session, inventory, store, writer, request, authority


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
async def test_access_capture_is_closed_before_any_source_or_secret_read(enabled: Any) -> None:
    writer = SqlCalibrationAccountAccess(None, None, enabled=enabled)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="disabled"):
        await writer.capture(None)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="disabled"):
        await reference_main.prepared_reference_account_access(None, None, enabled=enabled)  # type: ignore[arg-type]


@pytest.mark.parametrize("target", [0, 1])
async def test_first_receipt_produces_only_scoped_access_with_original_audit_sources(
    target: int,
) -> None:
    p, session, inventory, store, writer, request, authority = await fixture(target)
    originals = {
        key: payload_checksum(row.verification_details)
        for key, row in session.rows.items()
        if isinstance(row, Evidence)
    }
    count = len(session.rows)
    identity = await writer.capture(request)
    assert len(session.rows) == count + 3  # Proof and its real Audit/Outbox primitives.
    proof = session.rows[Evidence, identity]
    document = ModelAccountAccessDocument.model_validate(proof.verification_details)
    assert proof.verification_status == "verified"
    assert document.target.credential_binding_id == inventory.binding_id
    assert document.target == request.task.target
    assert document.expires_at - document.observed_at == timedelta(hours=24)
    assert (
        not {"usage", "metering_status", "price_status", "actual_cost_status"}
        & document.model_dump().keys()
    )
    assert all(
        payload_checksum(session.rows[key].verification_details) == digest
        for key, digest in originals.items()
    )
    assert all(session.rows[key].verification_status == "unverified" for key in originals)
    assert session.reservation.state == "pending"
    assert any(
        isinstance(row, ModelCalibrationStop) and row.reason == "framing_unverified"
        for row in session.rows.values()
    )
    events = [
        r
        for r in session.rows.values()
        if isinstance(r, OutboxEvent) and r.event_type == "gridcrew.model_account.observe.v1"
    ]
    assert len(events) == 1
    source = events[0].payload["result"]
    assert isinstance(source, dict)
    assert source["plan_checksum"] == p.checksum
    assert source["actual_cost_status"] == "unknown"
    assert source["metering_status"] == "unverified"
    assert await writer.capture(request) == identity and len(session.rows) == count + 3
    assert store.admission.verify_operation.await_count == 2
    assert authority.require.await_count == 2
    scope = AssetScopeContract(
        tenant_id=p.tenant_id, organization_id=p.organization_id, workspace_id=p.workspace_id
    )
    actual, read_document = await SqlModelTargetProof.account_document(
        cast(Any, session),
        scope,
        request.task.target,
        "model_account_access_v1",
        ModelAccountAccessDocument,
        deadline=datetime.now(UTC) + timedelta(minutes=5),
    )
    assert actual is proof and read_document == document
    with pytest.raises(ResourceNotFound):
        await SqlModelTargetProof.account_document(
            cast(Any, session),
            scope,
            request.task.target,
            "model_account_access_v1",
            ModelAccountAccessDocument,
            deadline=document.expires_at + timedelta(seconds=1),
        )


@pytest.mark.parametrize("target", [0, 1])
async def test_workspace_metadata_proofs_preserve_raw_inputs_and_scope_boundaries(
    target: int,
) -> None:
    p, session, _, _, writer, request, authority = await fixture(target)
    raw_sources = {
        key: (row.workspace_id, row.checksum, dict(row.verification_details))
        for key, row in session.rows.items()
        if isinstance(row, Evidence)
    }
    legacy = await writer.capture(request)
    sibling = AssetScopeContract(
        tenant_id=p.tenant_id, organization_id=p.organization_id, workspace_id=uuid4()
    )
    assert sibling.workspace_id is not None
    session.evaluation_scopes = [sibling.workspace_id]
    authority.require.return_value.collector = replace(
        authority.require.return_value.collector,
        workspace_scope=frozenset({p.workspace_id, sibling.workspace_id}),
    )
    with pytest.raises(ResourceNotFound):
        await SqlModelTargetProof.account_document(
            cast(Any, session),
            sibling,
            request.task.target,
            "model_account_access_v1",
            ModelAccountAccessDocument,
            deadline=datetime.now(UTC) + timedelta(minutes=5),
        )
    assert await writer.capture(request, evaluation_workspaces=True) == legacy
    proofs = [
        r
        for r in session.rows.values()
        if isinstance(r, Evidence) and r.source_kind == "model_account_access_v1"
    ]
    assert len(proofs) == 2 and all(r.workspace_id is not None for r in proofs)
    proof = next(r for r in proofs if r.workspace_id == sibling.workspace_id)
    assert proof.id != legacy and proof.organization_id == p.organization_id
    assert all(
        (
            session.rows[key].workspace_id,
            session.rows[key].checksum,
            session.rows[key].verification_details,
        )
        == value
        for key, value in raw_sources.items()
    )
    assert proof.verification_details == session.rows[Evidence, legacy].verification_details
    assert not {"input", "output", "messages", "content"} & proof.verification_details.keys()
    actual, _ = await SqlModelTargetProof.account_document(
        cast(Any, session),
        sibling,
        request.task.target,
        "model_account_access_v1",
        ModelAccountAccessDocument,
        deadline=datetime.now(UTC) + timedelta(minutes=5),
    )
    assert actual is proof
    for scope in (
        sibling.model_copy(update={"organization_id": uuid4()}),
        sibling.model_copy(update={"tenant_id": uuid4()}),
        sibling.model_copy(update={"workspace_id": uuid4()}),
    ):
        with pytest.raises(ResourceNotFound):
            await SqlModelTargetProof.account_document(
                cast(Any, session),
                scope,
                request.task.target,
                "model_account_access_v1",
                ModelAccountAccessDocument,
                deadline=datetime.now(UTC) + timedelta(minutes=5),
            )
    count = len(session.rows)
    assert await writer.capture(request, evaluation_workspaces=True) == legacy
    assert await writer.capture(request) == legacy and len(session.rows) == count
    assert session.reservation.state == "pending"


@pytest.mark.parametrize("fault", ["organization", "workspace", "duplicate", "bound"])
async def test_workspace_metadata_proofs_require_bounded_current_collector_scope(
    fault: str,
) -> None:
    p, session, _, _, writer, request, authority = await fixture()
    candidate = uuid4()
    session.evaluation_scopes = [candidate]
    context = authority.require.return_value.collector
    authority.require.return_value.collector = replace(
        context,
        organization_scope=frozenset() if fault == "organization" else context.organization_scope,
        workspace_scope=frozenset({p.workspace_id})
        if fault == "workspace"
        else frozenset({p.workspace_id, candidate}),
    )
    if fault == "duplicate":
        session.evaluation_scopes *= 2
    elif fault == "bound":
        session.evaluation_scopes = [uuid4() for _ in range(33)]
    count = len(session.rows)
    with pytest.raises(InvalidMutation, match=r"current_.*scope"):
        await writer.capture(request, evaluation_workspaces=True)
    assert len(session.rows) == count
    identity = await writer.capture(request)
    assert session.rows[Evidence, identity].workspace_id == p.workspace_id


@pytest.mark.parametrize("mode", [None, 0, 1, "organization"])
async def test_account_scope_does_not_coerce_caller_values(mode: Any) -> None:
    writer = SqlCalibrationAccountAccess(None, None, enabled=True)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="explicit boolean"):
        await writer.capture(None, evaluation_workspaces=mode)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "response", ["missing_usage", "wrong_model", "token_limit", "invalid", "timeout"]
)
async def test_failed_or_unknown_first_receipt_never_becomes_account_access(response: str) -> None:
    _, session, _, _, writer, request, _ = await fixture(response=response)
    count = len(session.rows)
    with pytest.raises(InvalidMutation, match="successful_actual_model"):
        await writer.capture(request)
    assert len(session.rows) == count and session.reservation.state == "pending"


@pytest.mark.parametrize(
    "change",
    [
        "receipt_missing",
        "receipt_hash",
        "target",
        "raw_bytes",
        "object_key",
        "scope",
        "input_payload",
        "graph",
        "old_proof",
    ],
)
@pytest.mark.parametrize("evaluation_workspaces", [False, True])
async def test_original_source_changes_cannot_mint_or_overwrite_account_proof(
    change: str, evaluation_workspaces: bool
) -> None:
    p, session, _, store, writer, request, _ = await fixture()
    receipt = next(r for r in session.rows.values() if isinstance(r, ModelCalibrationReceipt))
    output = session.rows[Evidence, receipt.output_evidence_id]
    source = next(
        r
        for r in session.rows.values()
        if isinstance(r, Evidence) and r.source_kind == "model_calibration_input_v1"
    )
    if change == "receipt_missing":
        del session.rows[ModelCalibrationReceipt, (p.tenant_id, receipt.call_id)]
    elif change == "receipt_hash":
        receipt.checksum = "0" * 64
    elif change == "target":
        output.verification_details["expected_target"]["credential_binding_id"] = str(uuid4())
        output.checksum = payload_checksum(output.verification_details)
    elif change == "raw_bytes":
        store.blobs.values[output.verification_details["object_key"]] = b"{}"
    elif change == "object_key":
        output.verification_details["object_key"] += "-changed"
        output.checksum = payload_checksum(output.verification_details)
    elif change == "scope":
        output.workspace_id = uuid4()
    elif change == "input_payload":
        key = source.verification_details["object_key"]
        store.blobs.values[key] += b" "
    elif change == "graph":
        output.verification_details["run_id"] = "changed-run"
        output.checksum = payload_checksum(output.verification_details)
    else:
        identity = await writer.capture(request, evaluation_workspaces=evaluation_workspaces)
        session.rows[Evidence, identity].source = "changed-source"
    before = len(session.rows)
    with pytest.raises((InvalidMutation, IdempotencyConflict)):
        await writer.capture(request, evaluation_workspaces=evaluation_workspaces)
    assert len(session.rows) == before


@pytest.mark.parametrize("change", ["new_binding", "expired", "revoked", "collector_changed"])
async def test_current_snapshot_scope_and_permissions_remain_required(change: str) -> None:
    p, session, inventory, _, writer, request, authority = await fixture()
    if change == "new_binding":
        writer.inventory = ModelTargetInventory(configured(), inventory.tenant_id)
    elif change == "expired":
        request = request.model_copy(
            update={
                "plan": p.model_copy(
                    update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
                )
            }
        )
    elif change == "revoked":
        authority.require.side_effect = AuthorizationDenied("revoked")
    else:
        authority.require.return_value.collector = replace(
            authority.require.return_value.collector, principal_id=uuid4()
        )
    before = len(session.rows)
    with pytest.raises((InvalidMutation, AuthorizationDenied, ValueError)):
        await writer.capture(request)
    assert len(session.rows) == before


async def test_prepared_capture_and_worker_reuse_one_inventory_without_reloading(
    monkeypatch: Any,
) -> None:
    p, _, inventory, store, _, request, _ = await fixture()
    # Construct the actual default-closed factory using synthetic dependencies.
    runtime = calibration_runtime(
        client=cast(Any, None),
        plan=p,
        inventory=inventory,
        authorization=cast(Any, None),
        executor=cast(
            Any,
            SimpleNamespace(
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            ),
        ),
        collector=cast(
            Any,
            SimpleNamespace(
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            ),
        ),
        sessions=store.sessions,
        blobs=store.blobs,
        reference_path=Path("docs/architecture/M3_MODEL_PRICE_REFERENCE.json"),
        environment="test",
        switch=store.authority.switch,
    )
    runtime = replace(runtime, store=store)
    subject = AuthorizationSubject(
        p.collector_principal_id,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        p.tenant_id,
        "software",
        "software",
        "software",
    )
    configured_bindings = ReferenceAgentStartupBindings(
        ReferenceCognitiveBindings(subject, inventory, cast(Any, Mock())), cast(Any, None)
    )
    identity = await reference_main.prepared_reference_account_access(
        configured_bindings, runtime, enabled=True
    )
    assert identity == await SqlCalibrationAccountAccess(store, inventory, enabled=True).capture(
        request, evaluation_workspaces=True
    )
    load, run = AsyncMock(side_effect=AssertionError("must not reload credentials")), AsyncMock()
    monkeypatch.setattr(reference_main, "load_reference_agent_bindings", load)
    monkeypatch.setattr(reference_main, "_run_worker", run)
    await reference_main.prepared_reference_agent_worker(
        cast(Any, Mock()), enabled=True, configured=configured_bindings
    )
    assert run.await_args is not None
    assert run.await_args.kwargs["bindings"].inventory is inventory
    load.assert_not_awaited()
    other = replace(runtime, inventory=ModelTargetInventory(configured(), inventory.tenant_id))
    with pytest.raises(InvalidMutation, match="same-process"):
        await reference_main.prepared_reference_account_access(
            configured_bindings, other, enabled=True
        )
