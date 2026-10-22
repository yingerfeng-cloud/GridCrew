"""Actual preceding File Skill, publication result and delivery services.

SQL transactions, IAM identities, blob persistence and (unless replaced by the
native probe) Temporal proofs are explicit ports. No capability result, result
Evidence, result link or Task receipt is seeded by this fixture.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest
from gridcrew_application import (
    AuthorizationRequest,
    PlatformService,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_tool_dispatches import SqlDocumentToolDispatches
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.file_tool_authorizations import SqlFileToolReadAuthorizations
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches
from gridcrew_persistence.file_tool_results import SqlFileToolResults
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalRound,
    Artifact,
    ArtifactVersion,
    CompensationReceipt,
    DigitalEmployee,
    ExecutionProjection,
    InputRequest,
    Principal,
    TaskDeliverable,
    TaskInputArtifact,
    TemporalDispatchRecord,
    TenantMembership,
)
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from gridcrew_persistence.publication_result_reader import SqlPublicationResultReader
from gridcrew_persistence.publication_results import SqlPublicationResults
from gridcrew_persistence.publication_write_checks import SqlPublicationWriteChecks
from gridcrew_persistence.selected_permissions import require_current_action
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_persistence.task_publication_dispatches import SqlTaskPublicationDispatches
from gridcrew_persistence.tool_authorizations import SqlDocumentToolSendAuthorizations
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    TaskFileInspectionGateway,
    platform_bindings,
)
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from gridcrew_worker_tool.publication_execution import TaskPublicationExecutor
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_round import ApprovalRoundFixture
from tests.fixtures.m3_delivery import DeliveryNative
from tests.fixtures.m3_publication_previews import PreviewRows
from tests.fixtures.m3_publication_writes import PublicationWriteFixture


class ExecutionRows(PreviewRows):
    """Small SQL port for actual producer services; never a PostgreSQL claim."""

    legacy: ClassVar[set[type[Any]]] = {
        SkillRun,
        ToolCall,
        SkillAttempt,
        ToolCallAttempt,
        SkillRunResult,
        ToolCallResult,
        FileToolDispatchRecord,
        DocumentToolDispatchRecord,
        DocumentTransportRecord,
        Artifact,
        ArtifactVersion,
        TaskInputArtifact,
        TaskDeliverable,
        DigitalEmployee,
        TenantMembership,
        CompensationReceipt,
        ExecutionProjection,
        InputRequest,
        TemporalDispatchRecord,
    }
    metadata_view: Any = None

    def begin_nested(self) -> Any:
        return self.begin()

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        try:
            async with super().begin():
                yield self
        finally:
            if self.metadata_view is not None:
                self.metadata_view.rows = self.rows

    def selected(self, query: Any) -> list[Any]:
        model = query.column_descriptions[0]["entity"]
        values = dict(query.compile().params)
        limit = values.pop("param_1", None)
        rows: list[Any] = (
            list(self.base.subject_operations.values())
            if model is ActivityOperation
            else list(self.rows.get(model, []))
        )

        def matches(row: Any, key: str, value: Any) -> bool:
            attribute = getattr(row, key.rsplit("_", 1)[0])
            if model is ActivityOperation and key == "attempt_count_1":
                assert value == 0
                return bool(attribute > value)
            return bool(attribute in value if isinstance(value, list) else attribute == value)

        rows = [r for r in rows if all(matches(r, k, v) for k, v in values.items())]
        if query._order_by_clauses:
            if model in {ToolCallResult, SkillRunResult}:
                rows.sort(key=lambda r: (r.created_at, r.id))
            elif model in {ToolCallAttempt, SkillAttempt}:
                rows.sort(key=lambda r: r.number)
            else:
                raise AssertionError("Unimplemented SQL ordering in explicit test port")
        return rows if limit is None else rows[:limit]

    async def scalar(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] in self.legacy:
            rows = self.selected(query)
            return rows[0] if rows else None
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is ApprovalRound:
            base = cast(ApprovalRoundFixture, self.base)
            p = query.compile().params
            owned = {
                a.id
                for a in base.approvals.values()
                if (a.tenant_id, a.task_id, a.approval_type)
                == (p["tenant_id_2"], p["task_id_1"], p["approval_type_1"])
            }
            rows = [
                r
                for r in base.rounds.values()
                if r.approval_id in owned
                and r.tenant_id == p["tenant_id_1"]
                and r.target_action == p["target_action_1"]
                and r.status_view in p["status_view_1"]
            ]
            return SimpleNamespace(
                all=lambda: sorted(rows, key=lambda r: (r.approval_id, r.round))[: p["param_1"]]
            )
        if query.column_descriptions[0]["entity"] in self.legacy | {ActivityOperation}:
            return SimpleNamespace(all=lambda: self.selected(query))
        return await super().scalars(query)

    async def get(self, model: type[Any], identity: Any) -> Any:
        if model in self.legacy:
            columns = tuple(model.__table__.primary_key.columns)
            keys = identity if isinstance(identity, tuple) else (identity,)
            assert len(columns) == len(keys)
            return next(
                (
                    r
                    for r in self.rows.get(model, [])
                    if all(
                        getattr(r, col.name) == value
                        for col, value in zip(columns, keys, strict=True)
                    )
                ),
                None,
            )
        return await super().get(model, identity)


class PublicationExecutionFixture:
    """Compose the same services as the production Tool/Artifact workers."""

    def __init__(self, f: PublicationWriteFixture) -> None:
        self.f, self.p, self.base = f, f.p, f.base
        self.database = cast(ExecutionRows, self.p.database)
        self.database.metadata_view = self.p.metadata.f.f
        self.sessions = cast(async_sessionmaker[AsyncSession], self.database)
        self.base.principals[self.base.collector.principal_id] = Principal(
            id=self.base.collector.principal_id, actor_type="service", status="active"
        )
        self.base.task.version = 1
        self.authorize_policy_reads()
        self.compose()

    def authorize_policy_reads(self) -> None:
        """Execute real current IAM around the existing policy storage port."""
        policies = self.base.d.policies
        policy_object = policies.get_object.return_value
        original_version = policies.get_version.side_effect

        async def authorized_object(subject: Any, kind: AssetKind, identity: Any) -> Any:
            assert kind is AssetKind.DATA_SCOPE_POLICY and identity == policy_object.id
            await require_current_action(
                self.p.authorization,
                subject,
                AuthorizationRequest(
                    "data_scope_policy:read",
                    "data_scope_policy",
                    identity,
                    ResourceScope(
                        policy_object.tenant_id,
                        policy_object.organization_id,
                        policy_object.workspace_id,
                    ),
                ),
                ResourceAttributes(policy_object.owner_principal_id, policy_object.status),
            )
            return policy_object

        async def authorized_version(*args: Any) -> Any:
            if args[1] is AssetKind.DATA_SCOPE_POLICY:
                await authorized_object(*args[:3])
            return await original_version(*args)

        policies.get_object.side_effect = authorized_object
        policies.get_version.side_effect = authorized_version

    @classmethod
    async def create(
        cls, monkeypatch: pytest.MonkeyPatch, origin: str = "http://127.0.0.1:18391"
    ) -> "PublicationExecutionFixture":
        return cls(
            await PublicationWriteFixture.create(monkeypatch, origin, row_type=ExecutionRows)
        )

    def compose(self, native: Any = None, write_native: Any = None) -> None:
        p, b, f, s = self.p, self.base, self.f, self.sessions
        native = native or f.native
        self.native = native

        async def workspace(*_: object) -> object:
            return f.workspace

        self.platform = cast(PlatformService, SimpleNamespace(get_workspace=workspace))
        source = SqlTaskAgentStepReader(s, b.producer, native, p.evidence)
        self.registrations = SqlCapabilityRegistrations(s, source, p.authorization)
        nested = SqlNestedToolCalls(
            s, self.registrations, native, NestedToolResolver(b.d.contracts)
        )
        self.result_reader = SqlPublicationResultReader(
            s, p.authorization, p.checks, p.evidence, self.platform
        )
        self.outputs = SqlTaskCapabilityOutputs(
            s,
            self.registrations,
            p.registry,
            b.d.checker._policies,
            p.artifacts,
            b.d.contracts,
            environments=p.environment_service,
            publications=self.result_reader,
        )
        self.checks = SqlCapabilityCallChecks(
            s,
            self.registrations,
            p.registry,
            b.d.checker._policies,
            self.platform,
            p.artifacts,
            p.environment_service,
            nested,
            self.outputs,
        )
        self.attempts = SqlCapabilityAttempts(s, self.registrations, native, nested)
        bindings = {binding.binding_id: binding for binding in platform_bindings()}
        file_dispatch = SqlFileToolDispatches(
            s,
            self.checks,
            self.attempts,
            native,
            bindings[FILE_TOOL_BINDING],
            authorizations=SqlFileToolReadAuthorizations(
                s, p.authorization, b.collector, p.blobs, environment="test"
            ),
        )
        doc_dispatch = SqlDocumentToolDispatches(
            s,
            self.checks,
            self.attempts,
            native,
            bindings[DOCUMENT_TOOL_BINDING],
            document_connector_binding(),
            p.targets,
            authorizations=SqlDocumentToolSendAuthorizations(
                s, p.authorization, b.collector, p.blobs, environment="test"
            ),
        )
        self.file_results = SqlFileToolResults(
            s, file_dispatch, p.authorization, b.collector, p.artifacts, self.outputs
        )
        doc_results = SqlDocumentToolResults(
            s, doc_dispatch, p.authorization, b.collector, p.artifacts, self.outputs
        )
        file_gateway = TaskFileInspectionGateway(file_dispatch, p.artifacts)
        doc_gateway = TaskDocumentReadGateway(doc_dispatch)
        file_skills = SqlFileSkillResults(
            s,
            self.checks,
            self.attempts,
            native,
            p.authorization,
            b.collector,
            p.artifacts,
            self.outputs,
            bindings[FILE_SKILL_BINDING],
        )
        citations = SqlCitationSkillResults(
            s,
            self.checks,
            self.attempts,
            native,
            p.authorization,
            b.collector,
            p.artifacts,
            self.outputs,
            bindings[CITATION_SKILL_BINDING],
        )
        self.file_executor = TaskFileSkillExecutor(file_skills, file_gateway, self.file_results)
        self.store = SqlTaskPublicationDispatches(
            SqlPublicationWriteChecks(
                b.producer,
                write_native or native,
                p.checks,
                p.evidence,
                self.outputs,
                self.platform,
            )
        )
        self.results = SqlPublicationResults(
            s, self.store, p.authorization, b.collector, p.artifacts, self.result_reader
        )
        self.publication = TaskPublicationExecutor(
            self.store, self.results, self.outputs, p.artifacts, p.credentials
        )
        self.executor = TaskCapabilityExecutor(
            self.checks,
            file_gateway,
            self.file_results,
            doc_gateway,
            doc_results,
            self.file_executor,
            TaskCitationSkillExecutor(citations, doc_gateway, doc_results),
            self.publication,
        )

    async def approved(self) -> TaskAgentStepRequest:
        """Keep actual original human approval, replacing its unused old predecessor port."""
        await self.f.approve()
        self.plan = await self.base.plan_reader.read(self.base.decision_request)
        self.verify_request = TaskAgentStepRequest(
            decision=self.base.decision_request,
            step=self.plan.steps[0],
            approval=self.f.request.approval,
        )
        prior = await self.executor.execute(self.verify_request)
        self.request = TaskAgentStepRequest(
            decision=self.base.decision_request,
            step=self.plan.steps[1],
            dependencies=(prior,),
            approval=self.f.request.approval,
        )
        return self.request

    def delivery(
        self, receipt: TaskAgentReceipt, native: Any = None
    ) -> SqlTaskAgentDeliveryPublisher:
        self.delivery_request = TaskAgentDeliveryRequest(
            decision=self.request.decision,
            plan=self.plan,
            receipts=(*self.request.dependencies, receipt),
            approval=self.request.approval,
        )
        self.delivery_native = native or DeliveryNative(self.delivery_request)
        self.delivery_reader = SqlTaskAgentDeliveryReader(
            self.sessions, self.base.producer, self.delivery_native, self.p.evidence
        )
        self.outputs._delivery = self.delivery_reader
        source = self.delivery_request.decision.inputs.input_references[0]
        c = self.request.decision.inputs.context
        version = self.p.metadata.versions[source.artifact_id, source.artifact_version]
        self.database.rows[TaskInputArtifact] = [
            TaskInputArtifact(
                tenant_id=c.scope.tenant_id,
                task_id=c.owner_id,
                artifact_id=source.artifact_id,
                artifact_version=source.artifact_version,
                input_role="primary",
            )
        ]
        self.database.rows[ArtifactVersion] = [
            ArtifactVersion(
                tenant_id=c.scope.tenant_id,
                artifact_id=source.artifact_id,
                version=source.artifact_version,
                checksum=version.checksum,
                size_bytes=version.size_bytes,
                media_type=version.media_type,
                storage_status=version.storage_status,
                scan_status=version.scan_status,
            )
        ]
        return SqlTaskAgentDeliveryPublisher(
            self.sessions,
            self.delivery_reader,
            self.outputs,
            self.p.authorization,
            self.base.collector,
            self.p.artifacts,
        )

    def mirror_m1(self) -> None:
        """Reflect actual committed M1 data into the same explicit SQL port."""
        c = self.base.decision_request.inputs.context
        self.database.rows[Artifact] = []
        self.database.rows[ArtifactVersion] = []
        for record in self.p.metadata.artifacts.values():
            versions = [
                v for (identity, _), v in self.p.metadata.versions.items() if identity == record.id
            ]
            creator = versions[0].created_by if versions else c.actor_principal_id
            self.database.rows[Artifact].append(
                Artifact(
                    id=record.id,
                    tenant_id=record.tenant_id,
                    workspace_id=record.workspace_id,
                    business_key=record.business_key,
                    status=record.status,
                    version=record.version,
                    current_version=record.current_version,
                    created_by=creator,
                    updated_by=creator,
                )
            )
            for version in versions:
                self.database.rows[ArtifactVersion].append(
                    ArtifactVersion(
                        tenant_id=record.tenant_id,
                        artifact_id=record.id,
                        version=version.version,
                        checksum=version.checksum,
                        size_bytes=version.size_bytes,
                        media_type=version.media_type,
                        storage_status=version.storage_status,
                        scan_status=version.scan_status,
                        created_by=version.created_by,
                    )
                )

    def controls(self, monkeypatch: pytest.MonkeyPatch) -> SqlTaskAgentControlStore:
        snapshot = AssembledReleaseSnapshot.model_validate(self.base.release.snapshot)
        self.base.release.digital_employee_id = snapshot.employee_id
        c = self.base.decision_request.inputs.context
        self.database.rows[DigitalEmployee] = [
            DigitalEmployee(
                id=snapshot.employee_id,
                tenant_id=c.scope.tenant_id,
                principal_id=c.actor_principal_id,
                status="active",
            )
        ]
        self.database.rows[TenantMembership] = [
            TenantMembership(
                id=self.p.iam.context.membership_id,
                tenant_id=c.scope.tenant_id,
                principal_id=c.actor_principal_id,
                status="active",
            )
        ]
        self.control_events: list[dict[str, Any]] = []

        async def projection(_: object, **kwargs: Any) -> None:
            if not any(
                e["source_event_id"] == kwargs["source_event_id"] for e in self.control_events
            ):
                self.control_events.append(kwargs)

        monkeypatch.setattr(
            "gridcrew_persistence.task_agent_controls._append_execution_event", projection
        )
        return SqlTaskAgentControlStore(self.sessions, self.p.authorization, self.p.artifacts)
