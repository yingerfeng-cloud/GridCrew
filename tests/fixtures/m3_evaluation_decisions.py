"""Actual repair/validation producers and historical reads; SQL, IAM and blobs are doubles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from gridcrew_application import AuthorizationSnapshot, PolicyGrant, ScopeType, policy_checksum
from gridcrew_application.artifacts import ArtifactObjectStore, ArtifactService, ArtifactStore
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.policy import (
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_application.tasks import TaskRecord, TaskService, TaskStore
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_native import NativeCognitionFact
from gridcrew_contracts.model_repairs import REPAIR_KIND
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import HttpModelTransport, encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
)
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_persistence.agent_decision_evidence import KIND
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.model_send_preparation import SqlEstimatedModelSendPreparer
from gridcrew_persistence.models import EmployeeRelease, Evidence
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_model_call_inputs import inputs as base_inputs
from tests.fixtures.m3_model_repairs import RepairFixture


class EvaluationDecisionFixture(EvaluationModelFixture):
    producer_fixture: RepairFixture
    result: CognitiveStepResult
    posts: int
    release: EmployeeRelease
    decision_reader: SqlEvaluationDecisionSources

    @classmethod
    async def collected(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        *,
        repair: bool = True,
        invalid: bool = False,
        fallback: bool = False,
        unknown_repair: bool = False,
        renew_repair: bool = False,
        estimated_inputs: bool = False,
    ) -> "EvaluationDecisionFixture":
        def inputs():  # type: ignore[no-untyped-def]
            value = base_inputs()
            return value.model_copy(
                update={"context": value.context.model_copy(update={"purpose": "evaluation"})}
            )

        monkeypatch.setattr("tests.fixtures.m3_model_messages.inputs", inputs)
        producer = RepairFixture(monkeypatch)
        if estimated_inputs:
            assert producer.grant.model_policy_definition is not None
            producer.grant = replace(
                producer.grant,
                model_policy_definition=producer.grant.model_policy_definition.model_copy(
                    update={"input_verification": "observed_usage_reference_v2"}
                ),
            )
            # Real v2 codec/capture/decisions; Task-usage authority is an explicit test port.
            outputs = (
                producer.d.checker.validator,
                producer.d.checker.semantic_validator,
                producer.d.checker.native_argument_validator,
            )
            composer = ModelMessageComposer(
                tuple(CompiledModelOutput(v.contract, v.schema_bytes) for v in outputs),
                agent_capabilities=tuple(producer.d.checker._contracts.values()),
                compact_schema_annotations=True,
            )
            send_preparer = SqlEstimatedModelSendPreparer(
                producer.send_preparer, VisibleChatInputEstimator(), enabled=True, composer=composer
            )
            producer.inputs._preparer = send_preparer
            producer.inputs._estimated_inputs_enabled = True
            producer.inputs._estimated_encoder = partial(
                encode_estimated_chat_payload, enabled=True
            )
            producer.inputs._input_estimator = VisibleChatInputEstimator()
            producer.producer._estimated_inputs_enabled = True
            producer.producer._usage_limits = cast(
                Any, SimpleNamespace(verify_candidate=AsyncMock())
            )
            producer.sender._preparer = send_preparer
            producer.sender._transport = HttpModelTransport(
                transport=httpx.MockTransport(producer.reply), estimated_inputs_enabled=True
            )
        if fallback:
            producer.primary_status = 429
        if unknown_repair:
            producer.repair_error = httpx.ReadTimeout("synthetic-repair-timeout")
        if not repair:
            import json

            producer.initial_text = json.dumps(producer.d.decision)
        if invalid:
            producer.repaired_text = "{}"
        try:
            if renew_repair:
                original = await producer.gateway.invoke(producer.prepared.request)
                source = await producer.producer.validate(producer.prepared.request, original)
                claim = await producer.store.prepare_repair(
                    producer.prepared.request, original, source
                )
                assert claim is not None and claim.claim is not None
                producer.attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
            result = await producer.runtime.run(producer.prepared.request)
        finally:
            await producer.http.aclose()
        f = cls.__new__(cls)
        f.__dict__.update(producer.__dict__)
        f.producer_fixture = producer
        f.reading = True
        f.now = datetime.now(UTC)
        f.result = result
        f.calls = [producer.call]
        f.call.model_policy_id = producer.prepared.request.policy.object_id
        f.call.model_policy_version = producer.prepared.request.policy.version
        f.attempts = list(producer.attempts.values())
        f.bindings = list(producer.bindings.values())
        f.rows_reads = 0
        f.on_row_read = f.on_evidence_read = f.on_task_read = None
        f.denied, f.reads, f.queries = set(), [], []
        f.native = f.native_source(result.invocation.receipt_id or f.receipts[-1].id)
        run = f.native.runs[0]
        activity = run.activities[0]
        assert isinstance(activity.fact, NativeCognitionFact)
        f.native = f.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "activities": (
                                activity.model_copy(
                                    update={
                                        "fact": activity.fact.model_copy(update={"result": result})
                                    }
                                ),
                            )
                        }
                    ),
                )
            }
        )
        c = producer.prepared.request.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        f.raw_task = TaskRecord(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            business_key="synthetic-history-decision",
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=f.actor.principal_id,
            owner_principal_id=f.task.owner_principal_id,
            employee_release_id=c.release.object_id,
            goal="合成历史决定核验",
            risk_level="low",
            input_manifest={},
            input_digest=c.input_digest,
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
        sessions = cast(async_sessionmaker[AsyncSession], f)
        f.reader = SqlEvaluationModelSources(
            sessions,
            f.reader_authorization,
            f.tasks,
            f.artifacts,
            f.blobs,
            normalize_transport_receipt,
            encode_chat_payload,
            environment="test",
            estimated_inputs_enabled=estimated_inputs,
            estimated_encoder=partial(encode_estimated_chat_payload, enabled=True)
            if estimated_inputs
            else None,
            input_estimator=VisibleChatInputEstimator() if estimated_inputs else None,
        )
        f.decision_reader = SqlEvaluationDecisionSources(
            sessions,
            f.reader,
            f.reader_authorization,
            f.artifacts,
            f.blobs,
            producer.d.checker,
            ModelCandidateDecoder(),
            environment="test",
            estimated_inputs_enabled=estimated_inputs,
        )
        return f

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        actions = tuple(
            a
            for a in ("task:read", "execution:read", "evidence:read", "employee_release:read")
            if a not in self.denied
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
            ScopeType.ORGANIZATION,
            organization_scope=frozenset({self.task.organization_id}),
            workspace_scope=frozenset({self.task.workspace_id}),
        )
        return AuthorizationSnapshot(self.actor, (grant,))

    async def scalars(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is Evidence:
            self.queries.append(query)
            calls = {str(c.id) for c in self.calls}
            return tuple(
                sorted(
                    (
                        e
                        for e in self.evidence.values()
                        if e.source_kind in {KIND, REPAIR_KIND}
                        and e.verification_details.get("call_id") in calls
                    ),
                    key=lambda r: r.id,
                )
            )
        return await super().scalars(query)

    async def scalar(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is EmployeeRelease:
            return self.release
        return await super().scalar(query)

    async def read_decisions(self) -> EvaluationCaseDecisionSources:
        return await self.decision_reader.read(self.collector, self.native)

    def edit_doc(self, identity: UUID, **updates: object) -> None:
        row = self.evidence[identity]
        doc = dict(row.verification_details)
        doc.update(updates)
        row.verification_details = doc
        row.checksum = payload_checksum(doc)
