"""Real capture/codec/read services; SQL, blob, native metadata and IAM lookup are doubles."""

from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationSnapshot,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
)
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_application.policy import (
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_application.tasks import TaskRecord, TaskService, TaskStore
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    NativeCognitionFact,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_input_estimates import PreparedEstimatedModelExchange
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
    estimate_chat_input,
)
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_input_store import InputStoreFixture
from tests.fixtures.m3_model_sending import prepared_exchange


class EvaluationModelFixture(InputStoreFixture):
    now: datetime
    receipt: ModelCallReceipt
    semantic: ModelCallInputs
    native: EvaluationCaseNativeSources
    reading: bool
    denied: set[str]
    reads: list[str]
    queries: list[Any]
    calls: list[ModelCall]
    attempts: list[ModelCallAttempt]
    bindings: list[ModelCallSendBinding]
    rows_reads: int
    on_row_read: Callable[[int], None] | None
    on_evidence_read: Callable[[UUID], None] | None
    on_task_read: Callable[[], None] | None
    raw_task: TaskRecord
    reader_authorization: AuthorizationService
    tasks: TaskService
    artifacts: ArtifactService
    reader: SqlEvaluationModelSources

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        *,
        primary: bool = True,
        estimated: bool = False,
        reported_usage: dict[str, int] | None = None,
    ) -> "EvaluationModelFixture":
        f = cls(monkeypatch)
        if not primary:
            target = prepared_exchange(primary=False)[0].target
            f.attempt.target_key = target.target_key
            f.context = f.context.model_copy(
                update={"send": f.context.send.model_copy(update={"target": target})}
            )
            f.prepared = replace(
                f.prepared,
                target=target,
                token_count=f.prepared.token_count.model_copy(update={"target": target}),
            )
            f.counter_template = f.prepared.token_count
            f.grant = replace(
                f.grant, allowed_model_targets=(target.target_key,), verified_targets=(target,)
            )
            import json

            body = json.loads(f.body)
            body["model"] = target.model
            f.body = json.dumps(body).encode()
        f.now = datetime.now(UTC)
        original = f.context.request
        semantic = ModelCallInputs.model_validate(
            {k: v for k, v in original.model_dump().items() if k in ModelCallInputs.model_fields}
        )
        semantic = semantic.model_copy(
            update={"context": semantic.context.model_copy(update={"purpose": "evaluation"})}
        )
        request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=original.budget_reservation_id,
        )
        f.call.request_body = request.model_dump(mode="json")
        f.call.call_key, f.call.request_hash, f.call.operation_id = (
            request.call_key,
            request.request_hash,
            model_operation_id(request),
        )
        f.call.model_policy_id, f.call.model_policy_version = (
            request.policy.object_id,
            request.policy.version,
        )
        f.call.created_at = f.now
        f.reservation.operation_id, f.reservation.request_hash = (
            f.call.operation_id,
            request.request_hash,
        )
        f.context = f.context.model_copy(
            update={
                "request": request,
                "send": f.context.send.model_copy(update={"request_hash": request.request_hash}),
            }
        )
        count = f.counter_template.model_copy(update={"request_hash": request.request_hash})
        f.prepared = replace(f.prepared, request=request, token_count=count)
        f.counter_template = count
        f.grant = replace(f.grant, model_policy_reference=request.policy)
        if estimated:
            # Explicit software producer port; actual v2 capture and read algorithms remain real.
            old = f.prepared
            cast(Any, f).prepared = PreparedEstimatedModelExchange(
                request,
                old.target,
                old.messages_json,
                estimate_chat_input(request, old.target, old.messages_json),
                old.credential,
            )
            f.inputs._estimated_inputs_enabled = True
            f.inputs._estimated_encoder = partial(encode_estimated_chat_payload, enabled=True)
            f.inputs._input_estimator = VisibleChatInputEstimator()
        captured = await f.capture()
        f.prepared = replace(f.prepared, input_binding=captured)
        await f.journal.begin_send(
            f.claim, expected_target=f.prepared.target, expected_input=captured
        )
        assert f.binding is not None
        send = ModelSendSnapshot.model_validate(f.binding.snapshot)
        stamp = datetime.now(UTC)
        f.context = ModelWireContext(
            request=request,
            send=send,
            observed_at=stamp,
            http_status=200,
            received_at=stamp,
            provider_request_id="synthetic-model-request",
        )
        if reported_usage is not None:
            import json

            wire = json.loads(f.body)
            wire["usage"] = reported_usage
            f.body = json.dumps(wire).encode()
        f.receipt = await f.record()
        await f.journal.append_receipt(f.call.tenant_id, f.call.id, f.receipt)
        row = f.receipts[-1]
        f.call.state = f.attempt.state = "received"
        f.semantic = semantic
        f.native = f.native_source(row.id)
        f.reading = False
        f.denied = set()
        f.reads = []
        f.queries = []
        f.calls = [f.call]
        f.attempts = [f.attempt]
        f.bindings = [f.binding]
        f.rows_reads = 0
        f.on_row_read = None
        f.on_evidence_read = None
        f.on_task_read = None
        f.raw_task = TaskRecord(
            id=f.task.id,
            tenant_id=f.task.tenant_id,
            business_key="synthetic-evaluation-model-source",
            organization_id=f.task.organization_id,
            workspace_id=f.task.workspace_id,
            requester_principal_id=f.collector.principal_id,
            owner_principal_id=f.task.owner_principal_id,
            employee_release_id=f.task.employee_release_id,
            goal="合成评测任务",
            risk_level="low",
            input_manifest={},
            input_digest=request.context.input_digest,
            version=1,
            created_at=f.now,
            dispatch_id=uuid4(),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        f.reader_authorization = AuthorizationService(
            cast(AuthorizationReader, f), cast(SecurityAuditWriter, f)
        )
        f.tasks = TaskService(
            f.reader_authorization,
            cast(TaskStore, SimpleNamespace(get_task=f.task_record)),
            environment="test",
        )
        f.artifacts = ArtifactService(
            f.reader_authorization,
            cast(ArtifactStore, SimpleNamespace(get_evidence=f.evidence_record)),
            cast(ArtifactObjectStore, f.blobs),
            environment="test",
            max_upload_bytes=10485760,
        )
        f.reader = SqlEvaluationModelSources(
            cast(async_sessionmaker[AsyncSession], f),
            f.reader_authorization,
            f.tasks,
            f.artifacts,
            f.blobs,
            normalize_transport_receipt,
            encode_chat_payload,
            environment="test",
            estimated_inputs_enabled=estimated,
            estimated_encoder=partial(encode_estimated_chat_payload, enabled=True)
            if estimated
            else None,
            input_estimator=VisibleChatInputEstimator() if estimated else None,
        )
        f.reading = True
        return f

    def native_source(self, receipt_id: UUID) -> EvaluationCaseNativeSources:
        r, send = self.context.request, self.context.send
        c = r.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        inputs = ModelCallInputs.model_validate(
            {k: v for k, v in r.model_dump().items() if k in ModelCallInputs.model_fields}
        )
        target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace="synthetic-history",
            workflow_id="synthetic-task",
            run_id="synthetic-physical-run",
            run_generation=1,
            workflow_build_id="synthetic-expected-build",
            input_digest=c.input_digest,
            release_checksum=c.release.checksum,
        )
        fact = NativeCognitionFact(
            inputs=inputs,
            result=CognitiveStepResult(
                invocation=ModelInvocationReference(
                    call_id=self.call.id,
                    request_hash=r.request_hash,
                    state="failed",
                    receipt_id=receipt_id,
                    reason_code="model.semantic_validation_required",
                )
            ),
        )
        return EvaluationCaseNativeSources(
            run_id=uuid4(),
            run_checksum="f" * 64,
            round_number=1,
            case_id="source_cite-N01",
            task_id=c.owner_id,
            runs=(
                EvaluationNativeRun(
                    target=target,
                    status="failed",
                    started_at=send.sent_at - timedelta(seconds=1),
                    closed_at=datetime.now(UTC),
                    observed_at=datetime.now(UTC),
                    next_run_id=None,
                    first_run_id=target.run_id,
                    started_input_checksum="a" * 64,
                    continued_input_checksum=None,
                    memo_checksum="b" * 64,
                    event_count=4,
                    history_bytes=1,
                    history_checksum="c" * 64,
                    worker_build_ids=(),
                    cancel_requested=False,
                    result=None,
                    failure_code="native.failure",
                    activities=(
                        EvaluationNativeActivity(
                            scheduled_event_id=1,
                            activity_id="synthetic-cognition",
                            activity_type="gridcrew.agent.cognitive.v1",
                            task_queue="synthetic-agent",
                            input_checksum="d" * 64,
                            result_checksum="e" * 64,
                            last_started_attempt=1,
                            terminal_started_event_id=2,
                            state="completed",
                            failure_code=None,
                            fact=fact,
                        ),
                    ),
                ),
            ),
        )

    async def task_record(self, tenant: UUID, identity: UUID) -> TaskRecord | None:
        self.reads.append("task")
        if self.on_task_read is not None:
            self.on_task_read()
        return (
            self.raw_task
            if (tenant, identity) == (self.raw_task.tenant_id, self.raw_task.id)
            else None
        )

    async def evidence_record(self, tenant: UUID, identity: UUID) -> EvidenceRecord | None:
        self.reads.append("evidence")
        row = self.evidence.get(identity)
        if row is None or row.tenant_id != tenant:
            return None
        if self.on_evidence_read is not None:
            self.on_evidence_read(identity)
        values: dict[str, Any] = {
            f.name: getattr(row, f.name) if f.name != "created_at" else self.now
            for f in fields(EvidenceRecord)
        }
        return EvidenceRecord(**values)

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        if not getattr(self, "reading", False):
            return await super().load(**kwargs)
        actions = tuple(
            a for a in ("task:read", "execution:read", "evidence:read") if a not in self.denied
        )
        self.reads.extend(actions)
        grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({self.task.workspace_id}),
        )
        return AuthorizationSnapshot(self.actor, (grant,))

    async def scalars(self, query: Any) -> object:
        if not getattr(self, "reading", False):
            return await super().scalars(query)
        self.queries.append(query)
        self.rows_reads += 1
        if self.on_row_read is not None:
            self.on_row_read(self.rows_reads)
        return {
            ModelCall: self.calls,
            ModelCallAttempt: self.attempts,
            ModelCallSendBinding: self.bindings,
            ModelCallStoredReceipt: self.receipts,
        }[query.column_descriptions[0]["entity"]]

    async def scalar(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is ModelCallStoredReceipt:
            parameters = query.compile().params
            return next(
                (
                    row
                    for row in self.receipts
                    if all(
                        getattr(row, key.rsplit("_", 1)[0]) == value
                        for key, value in parameters.items()
                        if key != "param_1"
                    )
                ),
                None,
            )
        return await super().scalar(query)

    async def read(self) -> EvaluationCaseModelSources:
        return await self.reader.read(self.collector, self.native)

    async def later_observation(
        self, *, unknown: bool = False, body: bytes | None = None, http_status: int = 200
    ) -> UUID:
        self.reading = False
        now = datetime.now(UTC)
        self.context = self.context.model_copy(
            update={
                "observed_at": now,
                "received_at": None if unknown else self.context.received_at or now,
                "http_status": None if unknown else http_status,
                "provider_request_id": None if unknown else "synthetic-model-request",
                "transport_error": "timeout" if unknown else None,
            }
        )
        receipt = await self.proof.record(
            self.context, b"" if unknown else body if body is not None else self.body
        )
        await self.journal.append_receipt(self.call.tenant_id, self.call.id, receipt)
        self.reading = True
        return next(row.id for row in self.receipts if receipt.model_dump(mode="json") == row.body)

    async def add_fallback_source(self) -> None:
        """Second-attempt SQL double with actual capture/normalization Evidence producers."""
        import json

        self.reading = False
        now = datetime.now(UTC)
        self.call.attempt_count = self.call.fence = 2
        self.call.state = "sending"
        target = prepared_exchange(primary=False)[0].target
        send = self.context.send.model_copy(
            update={"attempt": 2, "fence": 2, "target": target, "sent_at": now}
        )
        self.attempt = ModelCallAttempt(
            tenant_id=self.call.tenant_id,
            call_id=self.call.id,
            number=2,
            fence=2,
            claim_handle=uuid4(),
            owner_principal_id=self.semantic.context.actor_principal_id,
            target_key=target.target_key,
            state="sending",
            sent_at=now,
            lease_until=self.context.request.deadline,
        )
        self.binding = ModelCallSendBinding(
            tenant_id=self.call.tenant_id,
            call_id=self.call.id,
            attempt_number=2,
            snapshot=send.model_dump(mode="json"),
            checksum=payload_checksum(send.model_dump(mode="json")),
            input_evidence_id=None,
            input_evidence_checksum=None,
            input_payload_checksum=None,
        )
        self.context = self.context.model_copy(
            update={"send": send, "received_at": now, "observed_at": now}
        )
        body = json.loads(self.body)
        body["model"] = target.model
        receipt = await self.proof.record(self.context, json.dumps(body).encode())
        receipt_id = await self.journal.append_receipt(self.call.tenant_id, self.call.id, receipt)
        self.attempts.append(self.attempt)
        self.bindings.append(self.binding)
        run, activity = self.native.runs[0], self.native.runs[0].activities[0]
        assert isinstance(activity.fact, NativeCognitionFact) and activity.fact.result is not None
        result = activity.fact.result.model_copy(
            update={
                "invocation": activity.fact.result.invocation.model_copy(
                    update={"receipt_id": receipt_id}
                )
            }
        )
        fact = activity.fact.model_copy(update={"result": result})
        self.native = self.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={"activities": (activity.model_copy(update={"fact": fact}),)}
                    ),
                )
            }
        )
        self.reading = True
