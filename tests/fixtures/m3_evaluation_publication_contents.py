"""Actual Skill/preview/publication/M1 producers; SQL/native/IAM/blob/HTTP are ports."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from types import MappingProxyType, SimpleNamespace
from typing import Any, cast
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationSubject
from gridcrew_application.agent_decisions import HistoricalAgentDecisionCheck
from gridcrew_application.evaluation_decision_sources import HistoricalDecisionAnalysis
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.evaluation_decisions import (
    EvaluationCaseDecisionSources,
    HistoricalDecisionSource,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources, HistoricalModelCall
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    NativeCognitionFact,
    NativePublicationPreviewFact,
    NativeStepFact,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewDispatch
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt
from gridcrew_persistence.capability_models import SkillRun
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.evaluation_capability_sources import SqlEvaluationCapabilitySources
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
    TaskCommand,
)
from gridcrew_tool_gateway import document_publications as gateway
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.platform_tools import _inspect_file
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


class EvaluationPublicationFixture:
    f: PublicationExecutionFixture
    task: TaskRecord
    native: Any
    decisions: EvaluationCaseDecisionSources
    reader: SqlEvaluationContentSources
    checked: HistoricalAgentDecisionCheck
    on_query: Any
    on_bytes: Any
    queries: int
    byte_reads: int
    uncheckable: bool
    transport: Any
    subject: AuthorizationSubject

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Any,
        *,
        state: str = "success",
        transport: Any = None,
        origin: str = "http://127.0.0.1:18391",
    ) -> "EvaluationPublicationFixture":
        monkeypatch.setattr(ApprovalSubjectFixture, "purpose", "evaluation")
        x = cls()
        x.f = f = await PublicationExecutionFixture.create(monkeypatch, origin)
        x.transport = (
            transport
            if transport is not None
            else ServiceTransportDouble(tmp_path / "service-protocol")
        )
        monkeypatch.setattr(gateway, "_http", x.transport)
        await f.p.executor.execute(f.p.request)
        await f.approved()
        await f.store.prepare(f.request)
        if state == "physical":
            from gridcrew_persistence.task_publication_dispatches import (
                BoundPublicationWriteAuthority,
            )
            from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway

            checked = await f.store.prepare(f.request)
            await DocumentPublicationGateway(
                BoundPublicationWriteAuthority(f.store, f.request), f.p.artifacts, f.p.credentials
            ).publish(checked.approved.subject, checked.intent)
        elif state != "prepared":
            x.transport.fail_after_write = state == "unknown"
            try:
                await f.executor.execute(f.request)
            except gateway.PublicationOutcomeUnknown:
                assert state == "unknown"
        x.queries = x.byte_reads = 0
        x.on_query = x.on_bytes = None
        x.uncheckable = False
        c = f.request.decision.inputs.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        x.subject = replace(f.base.collector, principal_id=uuid4())
        x.task = TaskRecord(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            business_key="historical-publish",
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=f.base.task.requester_principal_id,
            owner_principal_id=f.base.task.owner_principal_id,
            employee_release_id=c.release.object_id,
            goal="合成历史发布核验",
            risk_level="high",
            input_manifest={},
            input_digest=c.input_digest,
            version=1,
            created_at=datetime.now(UTC),
            dispatch_id=uuid4(),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        template = SimpleNamespace(context=f.base.context, call=f.base.call, now=datetime.now(UTC))
        native = EvaluationModelFixture.native_source(
            cast(EvaluationModelFixture, template), f.base.receipts[-1].id
        )
        activities = [
            native.runs[0]
            .activities[0]
            .model_copy(
                update={
                    "fact": NativeCognitionFact(
                        inputs=f.request.decision.inputs, result=f.request.decision.cognition
                    )
                }
            )
        ]
        preview_op = f.base.subject_operations[f.p.request.operation_id]
        assert preview_op.external_receipt is not None
        sent = TaskPublicationPreviewDispatch.model_validate(
            preview_op.external_receipt["dispatch"]
        )

        def activity(
            native: TaskAgentNativeAttempt, fact: Any, number: int, name: str
        ) -> EvaluationNativeActivity:
            return EvaluationNativeActivity(
                scheduled_event_id=number,
                activity_id=native.activity_id,
                activity_type=name,
                task_queue="gridcrew.execution.tool.v1",
                input_checksum="a" * 64,
                result_checksum="b" * 64 if fact.result else None,
                last_started_attempt=native.attempt,
                terminal_started_event_id=number + 1,
                state="completed" if fact.result else "failed",
                failure_code=None if fact.result else "native.failure",
                fact=fact,
            )

        capture = f.p.request
        from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewEvidence

        preview = TaskPublicationPreviewEvidence.model_validate(
            preview_op.external_receipt["capture"]
        )
        activities.append(
            activity(
                sent.native,
                NativePublicationPreviewFact(
                    request=capture,
                    result=preview.reference(uuid5(capture.operation_id, "evidence")),
                ),
                10,
                "gridcrew.task.agent.publication_preview.v1",
            )
        )
        root = f.database.rows[SkillRun][0]
        result = f.database.rows[SkillRunResult][0]
        doc = CapabilityResultDocument.model_validate(result.body)
        request = TaskAgentStepRequest.model_validate(root.snapshot)
        skill_native = TaskAgentNativeAttempt.model_validate(
            f.database.rows[SkillAttempt][0].snapshot
        )
        activities.append(
            activity(
                skill_native,
                NativeStepFact(
                    request=request,
                    result=TaskAgentReceipt(
                        execution_id=result.id,
                        step_key=request.step.step_key,
                        capability=request.step.capability,
                        output=doc.output,
                        evidence_id=result.evidence_id,
                        evidence_checksum=result.checksum,
                        tool_operations=1,
                    ),
                ),
                20,
                "gridcrew.task.agent.execute_step.v1",
            )
        )
        operation = next(
            (
                o
                for o in f.base.subject_operations.values()
                if o.operation_type == "task_publication_write"
            ),
            None,
        )
        if operation is not None:
            saved = (operation.external_receipt or {}).get("result")
            returned = (
                TaskPublicationResultDocument.model_validate(saved).task_receipt()
                if saved
                else None
            )
            write_native = await f.f.native.native_attempt(sent.native.binding, f.request)
            activities.append(
                activity(
                    write_native,
                    NativeStepFact(request=f.request, result=returned),
                    30,
                    "gridcrew.task.agent.execute_step.v1",
                )
            )
        binding = sent.native.binding
        target = native.runs[0].target.model_copy(
            update={
                "namespace": binding.namespace,
                "workflow_id": binding.workflow_id,
                "run_id": binding.run_id,
                "workflow_build_id": binding.workflow_build_id,
            }
        )
        x.native = native.model_copy(
            update={
                "runs": (
                    native.runs[0].model_copy(
                        update={
                            "target": target,
                            "activities": tuple(activities),
                            "event_count": 40,
                        }
                    ),
                )
            }
        )
        ref = f.request.decision.cognition.decision
        assert ref is not None
        raw_doc = AgentDecisionEvidenceDocument.model_validate(
            f.base.evidence[ref.evidence_id].verification_details
        )
        x.decisions = EvaluationCaseDecisionSources(
            models=EvaluationCaseModelSources(
                run_id=x.native.run_id,
                run_checksum=x.native.run_checksum,
                round_number=1,
                case_id=x.native.case_id,
                task_id=x.native.task_id,
                native_source_checksum=native_model_source_checksum(x.native),
                calls=(
                    HistoricalModelCall(
                        call_id=f.base.call.id,
                        operation_id=f.base.call.operation_id,
                        request_hash=f.request.decision.cognition.invocation.request_hash,
                        inputs=f.request.decision.inputs,
                        budget_reservation_id=f.base.call.budget_reservation_id,
                        state="received",
                        attempts=(),
                    ),
                ),
                unresolved_cognition=(),
            ),
            rechecker_checksum="d" * 64,
            repairs=(),
            decisions=(
                HistoricalDecisionSource(
                    reference=ref,
                    attempt=1,
                    candidate_checksum=raw_doc.candidate_checksum,
                    recorded_checker_checksum=raw_doc.checker_checksum,
                    recorded_parsed_checksum=raw_doc.parsed_decision_checksum,
                    checked_at=raw_doc.checked_at,
                    recheck_result="checked_candidate",
                    recheck_reason=raw_doc.reason_code,
                    recheck_parsed_checksum=raw_doc.parsed_decision_checksum,
                    recheck_requires_approval=True,
                    planned_tool_operations=4,
                    disposition="request_approval",
                    selected_skill=f.base.d.skill,
                    agrees_with_recorded=True,
                ),
            ),
        )
        inventory = SqlEvaluationCapabilitySources(
            cast(async_sessionmaker[AsyncSession], x),
            x,
            f.p.authorization,
            f.p.registry,
            f.p.artifacts,
            x,
            authorization_blobs=f.p.blobs,
            environment="test",
        )
        x.reader = SqlEvaluationContentSources(
            inventory,
            x,
            deployed_agent_contracts(),
            partial(_inspect_file, bounded=True),
            publication_environments=f.p.environment_service,
        )
        from gridcrew_application.policy import Action

        f.p.iam.denied.update(
            a.value
            for a in Action
            if not a.value.endswith(":read") and a.value != "artifact:download"
        )
        read = f.p.blobs.get_bytes_bounded

        def bytes_read(key: str, bound: int) -> bytes:
            x.byte_reads += 1
            if x.on_bytes:
                x.on_bytes(x.byte_reads)
            return read(key, bound)

        monkeypatch.setattr(f.p.blobs, "get_bytes_bounded", bytes_read)
        return x

    async def read(self, subject: Any, native: Any) -> EvaluationCaseDecisionSources:
        return self.decisions

    async def read_with_checks(self, subject: Any, native: Any) -> HistoricalDecisionAnalysis:
        f = self.f
        checked = await f.base.d.checker.recheck_for_evaluation(
            subject=subject,
            request=f.base.prepared.request,
            release=f.base.d.m.release,
            response=json.dumps(f.base.d.decision).encode(),
        )
        ref = f.request.decision.cognition.decision
        assert ref is not None
        return HistoricalDecisionAnalysis(
            self.decisions, MappingProxyType({} if self.uncheckable else {ref.evidence_id: checked})
        )

    async def get_task(self, subject: Any, identity: Any) -> TaskRecord:
        assert (subject.tenant_id, identity) == (self.task.tenant_id, self.task.id)
        return self.task

    def __call__(self) -> "EvaluationPublicationFixture":
        return self

    async def __aenter__(self) -> "EvaluationPublicationFixture":
        return self

    async def __aexit__(self, *_: Any) -> None:
        pass

    def _selected(self, query: Any) -> list[Any]:
        self.queries += 1
        if self.on_query:
            self.on_query(self.queries)
        f = self.f
        model = query.column_descriptions[0]["entity"]
        rows: list[Any]
        if model is ActivityOperation:
            rows = list(f.base.subject_operations.values())
        elif model is Task:
            rows = [f.base.task]
        elif model is EmployeeRelease:
            rows = [f.base.release]
        elif model is Principal:
            rows = list(f.base.principals.values())
        elif model is Evidence:
            rows = list(f.base.evidence.values())
        elif model is Approval:
            rows = list(f.base.approvals.values())
        elif model is ApprovalRound:
            rows = list(f.base.rounds.values())
        elif model is ApprovalDecision:
            rows = list(f.base.decisions)
        elif model is TaskCommand:
            rows = list(f.base.commands.values())
        elif model is CommandReceipt:
            rows = list(f.base.command_receipts)
        else:
            rows = list(f.database.rows.get(model, ()))
        p = dict(query.compile().params)
        if model is Evidence and "verification_details_1" in p:
            rows = [
                r
                for r in rows
                if r.tenant_id == p["tenant_id_1"]
                and (
                    r.id in p["id_1"]
                    or (
                        r.source_kind == p["source_kind_1"]
                        and r.verification_details.get("task_id") == str(f.base.task.id)
                    )
                )
            ]
            return sorted(rows, key=lambda r: r.id)[: query._limit_clause.value]
        limit = p.pop("param_1", None)

        def match(row: Any, key: str, value: Any) -> bool:
            actual = getattr(row, key.rsplit("_", 1)[0])
            return bool(actual in value if isinstance(value, list) else actual == value)

        rows = [r for r in rows if all(match(r, k, v) for k, v in p.items())]
        columns = tuple(model.__table__.primary_key.columns)
        rows.sort(key=lambda r: tuple(getattr(r, c.name) for c in columns))
        return rows[:limit] if limit else rows

    async def scalars(self, query: Any) -> list[Any]:
        return self._selected(query)

    async def scalar(self, query: Any) -> Any:
        rows = self._selected(query)
        return rows[0] if rows else None

    async def get(self, model: Any, identity: Any) -> Any:
        return await self.f.database.get(model, identity)

    async def collect(self) -> Any:
        return await self.reader.read(self.subject, self.native)

    def refresh_native(self) -> None:
        self.decisions = self.decisions.model_copy(
            update={
                "models": self.decisions.models.model_copy(
                    update={"native_source_checksum": native_model_source_checksum(self.native)}
                )
            }
        )

    def rewrite_raw(self, kind: str, content: bytes) -> None:
        """Coherently alter the explicit metadata/blob port; physical send bytes stay original."""
        import hashlib

        from gridcrew_contracts.document_publications import publication_checksum
        from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewEvidence

        f = self.f
        operation = next(
            o
            for o in f.base.subject_operations.values()
            if o.operation_type
            == ("task_publication_preview" if kind == "preview" else "task_publication_write")
        )
        key = "capture" if kind == "preview" else "result"
        assert operation.external_receipt is not None
        cls = TaskPublicationPreviewEvidence if kind == "preview" else TaskPublicationResultDocument
        doc = cls.model_validate(operation.external_receipt[key])
        sha = hashlib.sha256(content).hexdigest()
        pin = doc.raw.model_copy(update={"checksum": sha})
        version = f.p.metadata.versions[pin.artifact_id, pin.artifact_version]
        f.p.metadata.versions[pin.artifact_id, pin.artifact_version] = replace(
            version, checksum=sha, size_bytes=len(content)
        )
        f.p.blobs.data[version.object_key] = content, "application/json"
        doc = doc.model_copy(update={"raw": pin, "body_bytes": len(content)})
        operation.external_receipt = {
            **operation.external_receipt,
            key: doc.model_dump(mode="json"),
        }
        operation.result_digest = payload_checksum(doc.model_dump(mode="json"))
        identity = uuid5(
            operation.operation_id
            if isinstance(doc, TaskPublicationPreviewEvidence)
            else doc.registration_id,
            "evidence",
        )
        evidence = f.base.evidence[identity]
        evidence.verification_details = doc.model_dump(mode="json")
        if isinstance(doc, TaskPublicationResultDocument):
            evidence.checksum = publication_checksum(doc)
            run = self.native.runs[0]
            facts = []
            for activity in run.activities:
                fact = activity.fact
                if isinstance(fact, NativeStepFact) and fact.request == f.request:
                    activity = activity.model_copy(
                        update={"fact": fact.model_copy(update={"result": doc.task_receipt()})}
                    )
                facts.append(activity)
            self.native = self.native.model_copy(
                update={"runs": (run.model_copy(update={"activities": tuple(facts)}),)}
            )
            self.refresh_native()
