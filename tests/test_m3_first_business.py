from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization import ActorContext, AuthenticationMethod
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.evaluation_runs import EVALUATION_RUN_NAMESPACE
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_authorizations import ModelAuthorizationBinding
from gridcrew_contracts.model_first_business import (
    ACCESS_ID,
    FAILED_FILE_RUN,
    FILE_APPROVAL_WITHDRAWAL,
    FILE_CAPTURE_RETEST,
    FILE_CHECKPOINT_RETRY,
    FILE_CHECKPOINT_RUN,
    FILE_CHECKPOINT_RUNS,
    FILE_RELEASE_ACCEPTANCE,
    FILE_RELEASE_FINAL,
    FILE_RELEASE_QUALIFICATION,
    FILE_RELEASE_REPLACEMENT,
    FILE_RELEASE_SEALING,
    FILE_RELEASE_SUPPLEMENT,
    FILE_RELEASE_SUPPLEMENT_KEY,
    FILE_RELEASE_SUPPLEMENT_REPLACEMENT,
    FILE_RELEASE_SUPPLEMENT_REPLACEMENT_KEY,
    FILE_SCOPE_RUN,
    FILE_SCORING_RUN,
    FILE_SEGMENTED_RUN,
    FILE_STAGED_QUALIFICATION,
    FILE_WITHDRAWAL_RETEST,
    KIND,
    PRIMARY,
    PRIMARY_ID,
    REPLACEMENT_FILE_RUN,
    SOURCE,
    STAGED_FILE_RUNS,
    STANDBY,
    STANDBY_ID,
    SUPERSEDED_FILE_RUNS,
    USE_ID,
    FirstBusinessApproval,
    FirstBusinessBasis,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_preparation import ModelTargetQuotePin
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import model_first_business as first
from gridcrew_persistence.evaluation_start_admission import _target_configuration
from gridcrew_persistence.models import Evidence
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_model_sending import software_native_window


@pytest.mark.parametrize(
    ("run_id", "case_id"),
    [
        (FILE_RELEASE_FINAL, "file_verify-N02"),
        (FILE_RELEASE_SUPPLEMENT, "file_verify-N03"),
        (FILE_RELEASE_SUPPLEMENT_REPLACEMENT, "file_verify-N03"),
    ],
)
def test_first_case_delivery_uses_frozen_catalog_fields(
    monkeypatch: pytest.MonkeyPatch, run_id: UUID, case_id: str
) -> None:
    verifier = import_module("scripts.confirm_m3_first_business")
    case = next(item for item in evaluation_preset().cases if item.case_id == case_id)
    task_id = uuid4()
    elapsed = 65_999_000_000
    monkeypatch.setattr(
        verifier,
        "observe_case_timing",
        lambda native: SimpleNamespace(automatic_ns=elapsed, known_human_wait_ns=0),
    )
    identity = {"run_id": run_id, "task_id": task_id, "case_id": case_id, "round_number": 1}
    native = SimpleNamespace(
        **identity,
        runs=(SimpleNamespace(status="completed", timing=SimpleNamespace(human_waits=())),),
    )
    delivery = SimpleNamespace(
        **identity,
        verification="recorded_graph_verified",
        effective_final_delivery=True,
        original_receipt=object(),
        output=SimpleNamespace(artifact_id=uuid4()),
        evidence_id=uuid4(),
        missing_fact_keys=(),
        unobservable_fact_keys=(),
        unmapped_result_ids=(),
        facts=case.expected_facts,
        references=case.expected_references,
    )
    approval = SimpleNamespace(run_id=run_id, task_id=task_id)
    assert verifier.verified_delivery(approval, native, delivery) == elapsed


def pilot() -> tuple[ModelCallRequest, FirstBusinessBasis, Evidence]:
    original = inputs()
    c = original.context
    now = datetime.now(UTC)
    approval = FirstBusinessApproval(
        scope=c.scope,
        run_id=uuid4(),
        release_id=c.release.object_id,
        candidate_checksum=c.release.checksum,
        suite_id=uuid4(),
        suite_version=3,
        suite_checksum="a" * 64,
        requester_id=uuid4(),
        executor_id=c.actor_principal_id,
        human_approval=TaskAgentHumanAssignment(approver_principal_id=uuid4()),
        observed_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=8),
    )
    req = ModelCallInputs.model_validate(
        {
            **original.model_dump(),
            "context": {**c.model_dump(), "purpose": "evaluation", "owner_id": approval.task_id},
            "deadline": now + timedelta(minutes=2),
        }
    )
    target = ModelTargetDescriptor.model_validate(
        {
            **_target_configuration(PRIMARY),
            "target_key": PRIMARY,
            "price_version": "test-price.v1",
            "credential_binding_id": uuid4(),
        }
    )
    basis = FirstBusinessBasis(approval=approval, target=target)
    row = Evidence(
        id=basis.identity,
        tenant_id=c.scope.tenant_id,
        organization_id=c.scope.organization_id,
        workspace_id=c.scope.workspace_id,
        source=SOURCE,
        source_kind=KIND,
        actor_id=approval.requester_id,
        request_id=str(approval.run_id),
        verification_status="verified",
        schema_version=1,
        service_or_model_version=target.model,
        data_time=basis.observed_at,
        checksum=payload_checksum(basis.model_dump(mode="json")),
        verification_details=basis.model_dump(mode="json"),
    )
    return (
        ModelCallRequest(
            **req.model_dump(),
            call_key=model_call_key(req),
            request_hash=model_request_hash(req),
            budget_reservation_id=uuid4(),
        ),
        basis,
        row,
    )


def test_deployment_basis_is_not_account_access_or_transferable_across_runs_and_workers() -> None:
    req, basis, row = pilot()
    first.validate_request(basis, req)
    first.validate_basis(
        row, basis, req.context.scope, basis.target, datetime.now(UTC), req.deadline
    )
    for field, invalid in (
        ("source", basis.target.base_url),
        ("request_id", str(uuid4())),
        ("source_kind", "model_account_access_v1"),
        ("workspace_id", uuid4()),
        ("actor_id", req.context.actor_principal_id),
        ("checksum", "f" * 64),
    ):
        original = getattr(row, field)
        setattr(row, field, invalid)
        with pytest.raises(ValueError):
            first.validate_basis(
                row, basis, req.context.scope, basis.target, datetime.now(UTC), req.deadline
            )
        setattr(row, field, original)
    for change in (
        {"owner_id": uuid4()},
        {"actor_principal_id": uuid4()},
        {"purpose": "sandbox"},
        {"input_revision": 2},
        {"run_generation": 2},
    ):
        with pytest.raises(ValueError):
            first.validate_request(
                basis, req.model_copy(update={"context": req.context.model_copy(update=change)})
            )
    for changed, when in (
        (basis.target.model_copy(update={"credential_binding_id": uuid4()}), datetime.now(UTC)),
        (basis.target, basis.expires_at),
    ):
        with pytest.raises(ValueError):
            first.validate_basis(row, basis, req.context.scope, changed, when, req.deadline)
    second = FirstBusinessBasis(
        approval=basis.approval.model_copy(update={"run_id": uuid4()}), target=basis.target
    )
    assert (
        basis.identity == second.identity == PRIMARY_ID
        and basis.approval.task_id != second.approval.task_id
    )


@pytest.mark.parametrize(
    ("migration_name", "key", "expected_run", "first_task"),
    [
        (
            "0136_m3_withdrawal_first_use",
            "m3.file-verify.v58.approval-withdrawal-single.20261124.v1",
            FILE_APPROVAL_WITHDRAWAL,
            "8e0ce9cb-0538-56d3-a4c4-e1c997f6786b",
        ),
        (
            "0137_m3_withdrawal_retest",
            "m3.file-verify.v58.withdrawal-retest.20261125.v1",
            FILE_WITHDRAWAL_RETEST,
            "bd45ca91-7468-5a83-8fb4-6e33fad1dde6",
        ),
    ],
)
def test_single_withdrawal_opening_binds_only_the_registered_first_round_task(
    migration_name: str, key: str, expected_run: UUID, first_task: str
) -> None:
    req, legacy, _ = pilot()
    migration = import_module(f"migrations.versions.{migration_name}")
    requester = "6c9c884b-a46a-5f69-b290-c8a293b48b86"
    tenant = "ad104a6e-62b5-5382-b8d9-68acd5bf958c"
    logical = payload_checksum({"actor": requester, "key": key})
    run = uuid5(EVALUATION_RUN_NAMESPACE, f"{tenant}:{logical}")
    assert run == expected_run and run in FILE_CHECKPOINT_RUNS
    decision = FirstBusinessApproval.model_validate(
        {**legacy.approval.model_dump(), "slot": migration.STAGE[1], "run_id": run}
    )
    assert (decision.source, decision.slot, str(run)) == migration.STAGE
    assert str(decision.task_id) == first_task
    basis = FirstBusinessBasis(approval=decision, target=legacy.target)
    for number, case_id in ((1, "S09"), (2, "S09"), (1, "N02")):
        task = uuid5(EVALUATION_RUN_NAMESPACE, f"{run}:{number}:file_verify-{case_id}")
        request = req.model_copy(
            update={"context": req.context.model_copy(update={"owner_id": task})}
        )
        if task == decision.task_id:
            first.validate_request(basis, request)
        else:
            with pytest.raises(ValueError):
                first.validate_request(basis, request)
    for change in ({"run_id": FILE_CAPTURE_RETEST}, {"slot": None}, {"slot": "file_evaluation"}):
        with pytest.raises(ValueError):
            FirstBusinessApproval.model_validate({**decision.model_dump(), **change})


async def test_consumption_rejects_repeat_or_unknown_and_standby_is_price_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    req, basis, row = pilot()
    monkeypatch.setattr(first, "request_basis", AsyncMock(return_value=(row, basis)))
    session = AsyncMock(spec=AsyncSession)
    session.get.return_value = None
    actor = ActorContext(
        principal_id=req.context.actor_principal_id,
        actor_type=ActorType.SERVICE,
        authentication_method=AuthenticationMethod.SERVICE_BEARER,
        tenant_id=row.tenant_id,
        membership_id=uuid4(),
        correlation_id=str(req.context.correlation_id),
        trace_id=uuid4().hex,
    )
    send = ModelSendSnapshot(
        tenant_id=row.tenant_id,
        fence=1,
        attempt=1,
        authorization=ModelAuthorizationBinding(evidence_id=uuid4(), evidence_checksum="a" * 64),
        native_window=software_native_window(req),
        target=basis.target,
        call_id=uuid4(),
        sent_at=datetime.now(UTC),
        request_hash=req.request_hash,
    )
    await first.consume_first_send(session, actor, req, send, PRIMARY_ID)
    (used,) = [
        call.args[0] for call in session.add.call_args_list if isinstance(call.args[0], Evidence)
    ]
    assert used.id == USE_ID
    reopened = AsyncMock(spec=AsyncSession)
    reopened.get.return_value = used
    pin = ModelTargetQuotePin(
        target=basis.target,
        access_evidence_id=row.id,
        access_evidence_checksum=row.checksum,
        price_evidence_id=uuid4(),
        price_evidence_checksum="b" * 64,
    )
    assert await first.read_used_basis(reopened, row, req, send, pin) == basis
    with pytest.raises(InvalidMutation, match="consumed"):
        await first.consume_first_send(reopened, actor, req, send, PRIMARY_ID)
    standby = FirstBusinessBasis(
        approval=basis.approval,
        target=ModelTargetDescriptor.model_validate(
            {**basis.target.model_dump(), **_target_configuration(STANDBY), "target_key": STANDBY}
        ),
    )
    assert standby.identity == STANDBY_ID
    with pytest.raises(ValueError):
        await first.read_used_basis(
            reopened,
            row,
            req,
            send.model_copy(update={"target": standby.target}),
            pin,
        )


def test_adr017_decisions_remain_single_use_across_runs_and_do_not_reuse_adr015() -> None:
    _, legacy, _ = pilot()
    assert "slot" not in legacy.model_dump(mode="json")["approval"]
    assert legacy.approval.access_id == ACCESS_ID and legacy.approval.use_id == USE_ID
    identities: list[UUID] = []
    for slot in ("file_evaluation", "rollout_evaluation"):
        approval = FirstBusinessApproval.model_validate(
            {**legacy.approval.model_dump(), "slot": slot}
        )
        scoped = FirstBusinessBasis(approval=approval, target=legacy.target)
        assert FirstBusinessBasis.model_validate_json(scoped.model_dump_json()) == scoped
        assert scoped.identity == approval.primary_id
        assert approval.primary_id == approval.model_copy(update={"run_id": uuid4()}).primary_id
        identities.extend((scoped.identity, approval.access_id, approval.use_id))
    assert len(set(identities)) == 6
    assert not {PRIMARY_ID, ACCESS_ID, USE_ID}.intersection(identities)


def test_zero_send_replacement_has_new_task_and_proof_but_no_new_use_or_access() -> None:
    _, legacy, _ = pilot()
    original = FirstBusinessApproval.model_validate(
        {**legacy.approval.model_dump(), "slot": "file_evaluation", "run_id": FAILED_FILE_RUN}
    )
    successor = FirstBusinessApproval.model_validate(
        {
            **original.model_dump(),
            "slot": "file_evaluation_replacement",
            "run_id": REPLACEMENT_FILE_RUN,
        }
    )
    assert (original.use_id, original.access_id) == (successor.use_id, successor.access_id)
    assert original.primary_id != successor.primary_id
    assert str(successor.task_id) == "49311b0b-74b0-57f4-bacc-0ea873ecb74c"
    with pytest.raises(ValueError, match="one exact"):
        FirstBusinessApproval.model_validate({**successor.model_dump(), "run_id": original.run_id})

    scoring = FirstBusinessApproval.model_validate(
        {**successor.model_dump(), "slot": "file_scoring", "run_id": FILE_SCORING_RUN}
    )
    assert scoring.access_id != successor.access_id and scoring.use_id != successor.use_id
    assert str(scoring.task_id) == "9e30dd02-0c78-5dbd-a3b8-b75a2fd45be4"
    with pytest.raises(ValueError, match="one exact"):
        FirstBusinessApproval.model_validate({**scoring.model_dump(), "run_id": successor.run_id})
    checkpoint = FirstBusinessApproval.model_validate(
        {**scoring.model_dump(), "slot": "file_case_checkpoint", "run_id": FILE_CHECKPOINT_RUN}
    )
    assert str(checkpoint.task_id) == "991b5ba5-fbdb-53b6-861b-14218b89b191"
    assert checkpoint.access_id != scoring.access_id and checkpoint.use_id != scoring.use_id
    with pytest.raises(ValueError, match="one exact"):
        FirstBusinessApproval.model_validate({**checkpoint.model_dump(), "run_id": scoring.run_id})
    retry = FirstBusinessApproval.model_validate(
        {
            **checkpoint.model_dump(),
            "slot": "file_case_checkpoint_retry",
            "run_id": FILE_CHECKPOINT_RETRY,
        }
    )
    assert str(retry.task_id) == "9d197da8-8acf-571b-b95e-d0b408da3b82"
    assert (retry.use_id, retry.access_id) == (checkpoint.use_id, checkpoint.access_id)
    assert retry.primary_id != checkpoint.primary_id


@pytest.mark.parametrize(
    ("revision", "request_key", "slot", "run", "prior_slot", "predecessor", "first_task"),
    [
        (
            "0131_m3_segmented_opening",
            "m3.file-verify.v58.20261123.segmented.v1",
            "file_segmented_evaluation",
            FILE_SEGMENTED_RUN,
            "file_scope_run",
            FILE_SCOPE_RUN,
            "d31902b4-8b23-5985-8a81-93399e8f949a",
        ),
        (
            "0132_m3_capture_retest",
            "m3.file-verify.v58.20261124.http-capture.v1",
            "file_capture_retest",
            FILE_CAPTURE_RETEST,
            "file_segmented_evaluation",
            FILE_SEGMENTED_RUN,
            "4234dc3a-a812-5462-b7c2-375f39f7f718",
        ),
        (
            "0139_m3_staged_qualification",
            "m3.file-verify.v58.staged-qualification.20261125.v1",
            "file_staged_qualification",
            FILE_STAGED_QUALIFICATION,
            "file_approval_withdrawal",
            FILE_APPROVAL_WITHDRAWAL,
            "0b0ee203-73cf-5e3c-a722-59d75a7f0ec9",
        ),
        (
            "0140_m3_release_qualification",
            "m3.file-verify.v58.release-qualification.20261125.v1",
            "file_release_qualification",
            FILE_RELEASE_QUALIFICATION,
            "file_staged_qualification",
            FILE_STAGED_QUALIFICATION,
            "44cf7ded-67ca-57ef-8fae-82b9d9b8a3bb",
        ),
        (
            "0141_m3_release_replacement",
            "m3.file-verify.v58.release-qualification.replacement.20261125.v1",
            "file_release_replacement",
            FILE_RELEASE_REPLACEMENT,
            "file_release_qualification",
            FILE_RELEASE_QUALIFICATION,
            "fecf49c1-388b-574e-988b-5acad21fbb85",
        ),
        (
            "0142_m3_release_sealing",
            "m3.file-verify.v58.release-sealing.20261125.v1",
            "file_release_sealing",
            FILE_RELEASE_SEALING,
            "file_release_replacement",
            FILE_RELEASE_REPLACEMENT,
            "a7e7a08f-70cc-54f6-8953-e905472152bb",
        ),
        (
            "0143_m3_release_acceptance",
            "m3.file-verify.v58.release-acceptance.20261126.v1",
            "file_release_acceptance",
            FILE_RELEASE_ACCEPTANCE,
            "file_release_sealing",
            FILE_RELEASE_SEALING,
            "b2dc6146-a89b-5b91-8c7b-541476a4c0fa",
        ),
        (
            "0144_m3_release_final",
            "m3.file-verify.v58.release-final.20261126.v1",
            "file_release_final",
            FILE_RELEASE_FINAL,
            "file_release_acceptance",
            FILE_RELEASE_ACCEPTANCE,
            "2c36eb9f-74da-5164-b788-3d567f0d9ff7",
        ),
        (
            "0146_m3_v58_supplement",
            FILE_RELEASE_SUPPLEMENT_KEY,
            "file_release_supplement",
            FILE_RELEASE_SUPPLEMENT,
            "file_release_final",
            FILE_RELEASE_FINAL,
            "cf00d9a6-e507-5ce8-8f1b-8e847b13292f",
        ),
        (
            "0147_m3_v58_supplement_retry",
            FILE_RELEASE_SUPPLEMENT_REPLACEMENT_KEY,
            "file_release_supplement_replacement",
            FILE_RELEASE_SUPPLEMENT_REPLACEMENT,
            "file_release_supplement",
            FILE_RELEASE_SUPPLEMENT,
            "0905c632-ce5f-50cb-9f3b-b28dce722637",
        ),
    ],
)
def test_one_segmented_opening_covers_only_the_registered_cohort(
    revision: str,
    request_key: str,
    slot: str,
    run: UUID,
    prior_slot: str,
    predecessor: UUID,
    first_task: str,
) -> None:
    migration = import_module(f"migrations.versions.{revision}")
    actor = "6c9c884b-a46a-5f69-b290-c8a293b48b86"
    key = payload_checksum({"actor": actor, "key": request_key})
    tenant = "ad104a6e-62b5-5382-b8d9-68acd5bf958c"
    assert run == uuid5(EVALUATION_RUN_NAMESPACE, f"{tenant}:{key}")
    _, basis, _ = pilot()
    old = FirstBusinessApproval.model_validate(
        {
            **basis.approval.model_dump(),
            "slot": prior_slot,
            "run_id": predecessor,
            "expires_at": basis.approval.observed_at + timedelta(hours=6),
        }
    )
    current = FirstBusinessApproval.model_validate(
        {
            **old.model_dump(),
            "slot": slot,
            "run_id": run,
            "expires_at": old.observed_at + timedelta(hours=6),
        }
    )
    assert (current.source, current.slot, str(current.run_id)) == migration.STAGE
    assert str(current.task_id) == first_task
    assert old.use_id != current.use_id and old.access_id != current.access_id
    assert SUPERSEDED_FILE_RUNS[predecessor] == current.primary_id
    with pytest.raises(ValueError, match="one exact"):
        FirstBusinessApproval.model_validate({**current.model_dump(), "run_id": predecessor})
    if run in STAGED_FILE_RUNS:
        for change in ({"slot": None}, {"expires_at": current.expires_at + timedelta(seconds=1)}):
            with pytest.raises(ValueError, match="staged qualification"):
                FirstBusinessApproval.model_validate({**current.model_dump(), **change})
