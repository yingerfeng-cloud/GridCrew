"""Real composer/quote logic with explicit transaction, IAM, native and counter doubles.

These tests prove orchestration and refusal paths, not PostgreSQL atomicity or paid calls.
"""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Self, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.model_call_identity import model_operation_id, model_request_hash
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.model_preparation import ModelPreparationDocument
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_budget import BudgetGrant, ReservationFact, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_execution import SqlTaskInputExecutionProof
from gridcrew_persistence.model_preparation import SqlModelCallPreparer
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.models import ActivityOperation, EmployeeRelease, Task
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_sql_model_targets import Fixture as TargetFixture
from tests.fixtures.m3_model_messages import MessageFixture
from tests.fixtures.m3_trusted_governance import pin_autonomy


class Transaction:
    def __init__(self, fixture: "Harness") -> None:
        self.fixture = fixture

    async def __aenter__(self) -> None:
        f = self.fixture
        self.before = f.operation, f.reservation
        f.in_transaction = True
        f.events.append("begin")

    async def __aexit__(self, error: object, *_: object) -> None:
        f = self.fixture
        if error is not None:
            f.operation, f.reservation = self.before
        f.events.append("rollback" if error else "commit")
        f.in_transaction = False


class Harness(TargetFixture):
    def __init__(self, mode: str = "valid", *, usage_based: bool = False) -> None:
        self.mode, self.m = mode, MessageFixture()
        pin_autonomy(self.m)
        self.m.rebind()
        self.semantic = ModelCallInputs.model_validate(
            self.m.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        super().__init__(data=self.semantic)
        if usage_based:
            self.grant = replace(
                self.grant,
                model_policy_definition=ModelPolicyDefinition(
                    name="synthetic usage policy", input_verification="observed_usage_reference_v2"
                ),
            )
            self.proof = SqlModelTargetProof(self.inventory, estimated_inputs_enabled=True)
        self.request = self.m.request
        c = self.semantic.context
        self.task = Task(
            tenant_id=c.scope.tenant_id,
            id=c.owner_id,
            employee_release_id=c.release.object_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
        )
        self.release = EmployeeRelease(
            tenant_id=c.scope.tenant_id,
            id=c.release.object_id,
            source_kind="assembly",
            status="executable",
            release_version=c.release.version,
            checksum=c.release.checksum,
            snapshot=self.m.release.model_dump(mode="json"),
        )
        self.operation = None
        self.reservation = None
        self.events: list[str] = []
        self.in_transaction = False
        self.native_checks = 0
        self.model_call: ModelCall | None = None
        self.preparer = SqlModelCallPreparer(
            cast(async_sessionmaker[AsyncSession], self),
            cast(SqlTaskInputExecutionProof, self),
            cast(SqlTaskModelBudgetAdmission, self),
            cast(SqlModelBudgetLedger, self),
            self.proof,
            cast(ArtifactService, self),
            self,
            cast(RuntimePolicyService, self),
            self.m.composer,
            self,
        )

    def __call__(self) -> Self:
        return self

    def begin(self) -> Transaction:
        return Transaction(self)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def execute(self, _: object, params: dict[str, object]) -> None:
        assert self.in_transaction
        assert (
            params["key"]
            == f"model-budget:{self.task.tenant_id}:{model_operation_id(self.semantic)}"
        )
        self.events.append("budget_lock")

    async def get(self, entity: object, _: object) -> Any:
        rows: dict[object, object] = {
            Task: self.task,
            EmployeeRelease: self.release,
            ActivityOperation: self.operation,
        }
        return rows[entity]

    async def scalar(self, statement: Any) -> Any:
        entity = statement.column_descriptions[0]["entity"]
        params = statement.compile().params.values()
        assert self.task.tenant_id in params
        if entity is Task:
            assert self.task.id in params
            return None if self.mode == "task_missing" else self.task
        if entity is EmployeeRelease:
            assert self.release.id in params
            return None if self.mode == "release_missing" else self.release
        if entity is ModelCall:
            return self.model_call
        if entity is ModelBudgetReservation:
            return self.reservation
        assert entity is ActivityOperation
        assert model_operation_id(self.semantic) in params
        return self.operation

    def add(self, row: ActivityOperation) -> None:
        assert self.in_transaction
        self.events.append("operation_insert")
        self.operation = row

    async def flush(self) -> None:
        self.events.append("flush")

    async def verify_current_inputs(
        self, session: AsyncSession, task: Task, inputs: ModelCallInputs
    ) -> ModelExecutionBinding:
        assert cast(object, session) is self and task is self.task and inputs == self.semantic
        self.native_checks += 1
        self.events.append("native")
        if self.mode == "native_denied" or (
            self.mode == "cancel_during_prepare" and self.native_checks == 2
        ):
            raise InvalidMutation("native Activity is no longer current")
        return ModelExecutionBinding(
            namespace="software",
            workflow_id="workflow",
            run_id="native-run",
            run_generation=1,
            workflow_type="software",
            workflow_task_queue="software",
            workflow_build_id="software",
        )

    async def verify_operation(
        self, session: AsyncSession, operation: ActivityOperation
    ) -> BudgetGrant:
        assert cast(object, session) is self and operation.request_hash == model_request_hash(
            self.semantic
        )
        self.events.append("admission")
        if self.mode == "admission_denied":
            raise AuthorizationDenied("current actor denied")
        return self.grant

    async def get_object(self, *_: object) -> SimpleNamespace:
        return SimpleNamespace(status="disabled" if self.mode == "prompt_disabled" else "active")

    async def get_version(
        self, _subject: object, kind: object, *_: object
    ) -> RuntimePolicyVersionRecord:
        if kind == "autonomy_policy":
            assert self.m.autonomy_policy is not None
            return self.m.autonomy_policy
        return self.m.prompt

    async def download(self, _subject: object, identity: UUID, _version: int) -> ArtifactDownload:
        return next(
            source
            for ref, source in zip(self.m.references, self.m.sources, strict=True)
            if ref.artifact_id == identity
        )

    async def verify_export(self, *_: object) -> None:
        self.events.append("export")
        if self.mode == "export_denied":
            raise AuthorizationDenied("current egress denied")

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages: bytes,
    ) -> ModelInputTokenCount:
        self.events.append("count")
        if self.mode == "counter_missing":
            raise ValueError("private input must not appear")
        return ModelInputTokenCount(
            request_hash=model_request_hash(request)
            if self.mode != "wrong_count_request"
            else "f" * 64,
            target=target
            if self.mode != "wrong_count_target"
            else target.model_copy(update={"credential_binding_id": uuid4()}),
            messages_checksum=hashlib.sha256(messages).hexdigest(),
            tokenizer_profile="software.count.v1",
            tokenizer_profile_checksum="d" * 64,
            input_token_upper_bound=request.max_input_tokens + 1
            if self.mode == "count_exceeded"
            else 500,
            includes_chat_framing=True,
        )

    async def reserve_in_session(
        self,
        session: AsyncSession,
        tenant: UUID,
        operation_id: UUID,
        request_hash: str,
        amount: Decimal,
    ) -> ReservationFact:
        assert cast(object, session) is self and self.in_transaction and self.operation is not None
        self.events.append("reserve")
        if self.mode == "funding_denied":
            raise InvalidMutation("budget exhausted")
        if self.reservation is None:
            self.reservation = ModelBudgetReservation(
                id=uuid4(),
                tenant_id=tenant,
                operation_id=operation_id,
                request_hash=request_hash,
                amount=amount,
                state="held",
                sent_at=None,
            )
        r = self.reservation
        if self.mode == "bad_reservation_state":
            return ReservationFact(r.id, operation_id, amount, "settled", None)
        return ReservationFact(r.id, operation_id, amount, r.state, r.sent_at)


@pytest.mark.parametrize("change", ["disabled", "replaced"])
async def test_autonomy_is_rechecked_after_artifact_io(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = Harness()
    download = f.download
    changed = False

    async def read(*args: Any) -> ArtifactDownload:
        nonlocal changed
        result = await download(*args)
        changed = True
        if change == "replaced":
            assert f.m.autonomy_policy is not None
            p = f.m.autonomy_policy.snapshot
            p = p.model_copy(
                update={"definition": p.definition.model_copy(update={"name": "replaced"})}
            )
            f.m.autonomy_policy = RuntimePolicyVersionRecord(
                p, payload_checksum(p.model_dump(mode="json"))
            )
        return result

    async def parent(_subject: object, kind: object, *_: object) -> SimpleNamespace:
        return SimpleNamespace(
            status="disabled"
            if changed and kind == "autonomy_policy" and change == "disabled"
            else "active"
        )

    monkeypatch.setattr(f, "download", read)
    monkeypatch.setattr(f, "get_object", parent)
    with pytest.raises(InvalidMutation, match="autonomy policy"):
        await f.preparer.prepare(f.semantic)
    assert "count" not in f.events and f.operation is None and f.reservation is None


async def test_semantic_inputs_receive_real_allocated_reservation_and_immutable_quote_pins() -> (
    None
):
    f = Harness()
    prepared = await f.preparer.prepare(f.semantic)
    assert f.operation is not None and f.reservation is not None
    assert prepared.budget_reservation_id == f.reservation.id != f.request.budget_reservation_id
    assert prepared.request_hash == f.request.request_hash
    doc = ModelPreparationDocument.model_validate(f.operation.external_receipt)
    assert f.operation.result_digest == payload_checksum(doc.model_dump(mode="json"))
    assert (
        doc.amount_cny == Decimal("0.072")
        and doc.messages_checksum == hashlib.sha256(f.m.compose()).hexdigest()
    )
    assert f.events == [
        "begin",
        "budget_lock",
        "native",
        "admission",
        "export",
        "export",
        "count",
        "count",
        "native",
        "operation_insert",
        "flush",
        "reserve",
        "commit",
    ]
    f.events.clear()
    again = await f.preparer.prepare(f.semantic)
    assert again == prepared and "operation_insert" not in f.events and "reserve" in f.events
    assert f.operation.external_receipt == doc.model_dump(mode="json")


@pytest.mark.parametrize(
    "mode",
    [
        "native_denied",
        "task_missing",
        "release_missing",
        "admission_denied",
        "prompt_disabled",
        "export_denied",
        "counter_missing",
        "wrong_count_request",
        "wrong_count_target",
        "count_exceeded",
        "cancel_during_prepare",
    ],
)
async def test_preflight_failure_creates_neither_operation_nor_funding(mode: str) -> None:
    f = Harness(mode)
    with pytest.raises((InvalidMutation, AuthorizationDenied)) as caught:
        await f.preparer.prepare(f.semantic)
    assert f.operation is None and f.reservation is None
    assert "reserve" not in f.events and "operation_insert" not in f.events
    assert f.events[-1] == "rollback" and "private input" not in str(caught.value)


@pytest.mark.parametrize("mode", ["funding_denied", "bad_reservation_state"])
async def test_transaction_owns_operation_and_funding_together(mode: str) -> None:
    f = Harness(mode)
    with pytest.raises(InvalidMutation):
        await f.preparer.prepare(f.semantic)
    assert "operation_insert" in f.events and "reserve" in f.events
    assert f.events[-1] == "rollback" and f.operation is None and f.reservation is None


async def test_revised_input_without_lineage_proof_cannot_reserve_funds() -> None:
    f = Harness()
    f.semantic = f.semantic.model_copy(
        update={
            "context": f.semantic.context.model_copy(
                update={"input_revision": 2, "logical_step": "input-plan-2"}
            )
        }
    )
    with pytest.raises(InvalidMutation, match="revision proof"):
        await f.preparer.prepare(f.semantic)
    assert f.operation is None and f.reservation is None
    assert "reserve" not in f.events and "count" not in f.events


async def test_deadline_expiry_during_funding_rolls_back_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Harness()
    reserve = f.reserve_in_session

    class ExpiredClock:
        @classmethod
        def now(cls, _: object) -> datetime:
            return f.semantic.deadline.astimezone(UTC) + timedelta(seconds=1)

    async def expire_after_reserve(*args: Any) -> ReservationFact:
        fact = await reserve(*args)
        monkeypatch.setattr("gridcrew_persistence.model_preparation.datetime", ExpiredClock)
        return fact

    monkeypatch.setattr(f, "reserve_in_session", expire_after_reserve)
    with pytest.raises(InvalidMutation, match="deadline"):
        await f.preparer.prepare(f.semantic)
    assert "reserve" in f.events and f.events[-1] == "rollback"
    assert f.operation is None and f.reservation is None


@pytest.mark.parametrize(
    "change", ["receipt_missing", "digest", "request_hash", "count", "message"]
)
async def test_recovery_cannot_rewrite_preparation_or_upgrade_legacy_operation(change: str) -> None:
    f = Harness()
    await f.preparer.prepare(f.semantic)
    assert f.operation is not None
    if change == "receipt_missing":
        f.operation.external_receipt = None
    elif change == "digest":
        f.operation.result_digest = "f" * 64
    elif change == "request_hash":
        f.operation.request_hash = "f" * 64
    else:
        doc = ModelPreparationDocument.model_validate(f.operation.external_receipt)
        doc = doc.model_copy(
            update={"count_checksums": ("a" * 64, "b" * 64)}
            if change == "count"
            else {"messages_checksum": "f" * 64}
        )
        f.operation.external_receipt = doc.model_dump(mode="json")
        f.operation.result_digest = payload_checksum(f.operation.external_receipt)
    original = f.operation.external_receipt
    with pytest.raises(IdempotencyConflict):
        await f.preparer.prepare(f.semantic)
    assert f.operation.external_receipt == original


def test_preparation_document_rejects_nonfinite_funds_and_duplicate_targets() -> None:
    # The quote fixture includes a fully typed preparation for contract boundary tests.
    f = TargetFixture()
    assert f.operation is not None
    d = f.operation.external_receipt
    assert d is not None
    for amount in ("NaN", "Infinity", "0", "1.00000001"):
        with pytest.raises(ValidationError):
            ModelPreparationDocument.model_validate({**d, "amount_cny": amount})
    pins = d["quote_pins"]
    assert isinstance(pins, list)
    with pytest.raises(ValidationError):
        ModelPreparationDocument.model_validate({**d, "quote_pins": [pins[0], pins[0]]})


@pytest.mark.parametrize("state", ["received", "unknown", "sending"])
@pytest.mark.parametrize("funds", ["held", "pending", "settled"])
async def test_sent_preparation_recovery_does_not_reload_credentials_recount_or_reserve(
    state: str,
    funds: str,
) -> None:
    f = Harness()
    request = await f.preparer.prepare(f.semantic)
    assert f.operation is not None and f.reservation is not None
    original = f.operation.external_receipt
    f.reservation.state, f.reservation.sent_at = funds, datetime.now(UTC)
    f.model_call = ModelCall(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        operation_id=f.operation.operation_id,
        call_key=request.call_key,
        request_hash=request.request_hash,
        request_body=request.model_dump(mode="json"),
        budget_reservation_id=request.budget_reservation_id,
        deadline=request.deadline,
        state=state,
    )
    # A new process has new credential bindings, possibly no keys and calls disabled.
    from gridcrew_config.model_gateway import ModelGatewaySettings

    restarted = ModelTargetInventory(ModelGatewaySettings(), f.task.tenant_id)
    assert restarted.binding_id != f.inventory.binding_id and not restarted.calls_enabled
    f.preparer._targets = SqlModelTargetProof(restarted)
    f.mode = "counter_missing"
    f.events.clear()
    assert await f.preparer.prepare(f.semantic) == request
    assert f.events == [
        "begin",
        "budget_lock",
        "native",
        "admission",
        "export",
        "export",
        "native",
        "commit",
    ]
    assert f.operation.external_receipt == original


@pytest.mark.parametrize("state", ["registered", "claimed"])
async def test_unsent_preparation_cannot_use_the_recovery_path(state: str) -> None:
    from gridcrew_config.model_gateway import ModelGatewaySettings

    f = Harness()
    request = await f.preparer.prepare(f.semantic)
    assert f.operation is not None
    f.model_call = ModelCall(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        operation_id=f.operation.operation_id,
        call_key=request.call_key,
        request_hash=request.request_hash,
        request_body=request.model_dump(mode="json"),
        budget_reservation_id=request.budget_reservation_id,
        deadline=request.deadline,
        state=state,
    )
    f.preparer._targets = SqlModelTargetProof(
        ModelTargetInventory(ModelGatewaySettings(), f.task.tenant_id)
    )
    f.events.clear()
    with pytest.raises(InvalidMutation, match="enabled controlled configuration"):
        await f.preparer.prepare(f.semantic)
    assert "reserve" not in f.events and "count" not in f.events


@pytest.mark.parametrize("change", ["released", "unsent", "amount", "identity", "missing"])
async def test_saved_response_does_not_bypass_original_funding_facts(change: str) -> None:
    f = Harness()
    request = await f.preparer.prepare(f.semantic)
    assert f.operation is not None and f.reservation is not None
    f.reservation.sent_at = datetime.now(UTC)
    f.model_call = ModelCall(
        id=uuid4(),
        tenant_id=f.task.tenant_id,
        operation_id=f.operation.operation_id,
        call_key=request.call_key,
        request_hash=request.request_hash,
        request_body=request.model_dump(mode="json"),
        deadline=request.deadline,
        budget_reservation_id=request.budget_reservation_id,
        state="received",
    )
    if change == "released":
        f.reservation.state = "released"
    elif change == "unsent":
        f.reservation.sent_at = None
    elif change == "amount":
        f.reservation.amount += Decimal("0.01")
    elif change == "identity":
        f.reservation.id = uuid4()
    else:
        f.reservation = None
    f.events.clear()
    with pytest.raises(InvalidMutation, match="original sent funding"):
        await f.preparer.prepare(f.semantic)
    assert "reserve" not in f.events and "count" not in f.events
