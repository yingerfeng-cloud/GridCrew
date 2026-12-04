"""Publication transport authority/Artifact doubles, never a real write approval proof."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import ArtifactService, AuthorizationDenied, AuthorizationSubject
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.document_publications import (
    PublicationPermit,
    PublicationPhase,
    PublicationTarget,
)
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.document_publications import (
    DocumentPublicationInput,
    DocumentPublicationIntent,
    DocumentPublicationPreview,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalParameters,
    TaskAgentApprovalPreviewReference,
    TaskAgentApprovalStep,
    TaskAgentApprovalSubject,
    task_agent_approval_subject_checksum,
)
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewTarget
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor
from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway
from gridcrew_tool_gateway.publication_bindings import publication_bindings

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture


class PublicationAuthorityDouble:
    """Explicit stand-in for future current SQL/native/approval/claim/egress verification."""

    def __init__(self, permit: PublicationPermit) -> None:
        self.permit = permit
        self.denied = False
        self.calls: list[PublicationPhase] = []

    async def require(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        self.calls.append(phase)
        if self.denied:
            raise AuthorizationDenied("synthetic publication authority revoked")
        return replace(self.permit, phase=phase)

    async def dispatch(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        request_phase: PublicationPhase,
    ) -> None:
        # Transport fixture only. Production must persist its own native/budget fact.
        if self.denied or permit.intent_checksum != intent.checksum:
            raise AuthorizationDenied("synthetic publication dispatch revoked")

    async def observe(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: Literal["lookup", "write"],
        status: int,
        raw_response: bytes,
        observed_at: datetime,
    ) -> None:
        # Explicit transport-only double. The production port persists original sends.
        assert phase in {"lookup", "write"} and status in {200, 404} and raw_response


class PublicationCredentialDouble:
    def __init__(self, authority: PublicationAuthorityDouble) -> None:
        self.authority = authority
        self.revoke = False

    async def resolve(self, permit: PublicationPermit) -> str:
        if self.revoke:
            self.authority.denied = True
        return "fixture-only"


@dataclass
class PublicationCase:
    fixture: ApprovalSubjectFixture
    intent: DocumentPublicationIntent
    subject: AuthorizationSubject
    authority: PublicationAuthorityDouble
    credentials: PublicationCredentialDouble
    artifacts: AsyncMock
    gateway: DocumentPublicationGateway

    @classmethod
    async def create(cls, monkeypatch: pytest.MonkeyPatch, origin: str) -> "PublicationCase":
        f = await ApprovalSubjectFixture.create(monkeypatch, automatic_seconds=300)
        c = f.decision_request.inputs.context
        target = PublicationTarget(
            "synthetic.publications.v1",
            AssetScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
            origin,
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        )
        tool, connector = publication_bindings()
        tool_ref = AssetVersionContract(
            kind="tool", scope=c.scope, object_id=uuid4(), version=1, checksum="b" * 64
        )
        connector_ref = AssetVersionContract(
            kind="connector", scope=c.scope, object_id=uuid4(), version=1, checksum="c" * 64
        )
        env = AssetVersionContract(
            kind="connector_environment",
            scope=c.scope,
            object_id=uuid4(),
            version=1,
            checksum="d" * 64,
        )
        source = f.d.m.sources[0]
        intent = DocumentPublicationIntent(
            scope=c.scope,
            task_id=c.owner_id,
            release=c.release,
            input_revision=c.input_revision,
            input_digest=c.input_digest,
            step_key="publish.document",
            tool=tool_ref,
            connector=connector_ref,
            environment=env,
            target_key=target.target_key,
            target_checksum=target.checksum,
            parameters=DocumentPublicationInput(
                source=f.decision_request.inputs.input_references[0],
                publication_key="synthetic.result",
                expected_version=0,
            ),
            media_type=cast(Literal["text/plain", "application/json"], source.media_type),
            size_bytes=source.size_bytes,
            expires_at=f.request.deadline_at,
        )
        authority = PublicationAuthorityDouble(
            PublicationPermit(
                f.original_actor,
                intent.checksum,
                "preview",
                DependencyDescriptor(
                    asset_reference_from_contract(tool_ref),
                    tool.binding_id,
                    tool.implementation_digest,
                    tool.input_schema_checksum,
                    tool.output_schema_checksum,
                ),
                DependencyDescriptor(
                    asset_reference_from_contract(connector_ref),
                    connector.binding_id,
                    connector.implementation_digest,
                    connector.input_schema_checksum,
                    connector.output_schema_checksum,
                ),
                asset_reference_from_contract(env),
                target,
            )
        )
        credentials = PublicationCredentialDouble(authority)
        artifacts = AsyncMock()
        artifacts.download_bounded.return_value = source
        gateway = DocumentPublicationGateway(
            authority, cast(ArtifactService, artifacts), credentials
        )
        return cls(f, intent, f.d.subject, authority, credentials, artifacts, gateway)

    def grant(self, preview: DocumentPublicationPreview) -> None:
        """Manufacture transport-test facts only; no actual human/Task permission is claimed."""
        intent, f, permit = self.intent, self.fixture, self.authority.permit
        parameter_sha = publication_checksum(intent.parameters)
        preview_ref = TaskAgentApprovalPreviewReference(
            operation_id=intent.operation_id,
            tool=intent.tool,
            connector=intent.connector,
            environment=intent.environment,
            target=PayloadReference(
                artifact_id=uuid4(),
                artifact_version=1,
                checksum=publication_checksum(TaskPublicationPreviewTarget(intent=intent)),
            ),
            parameters=PayloadReference(
                artifact_id=uuid4(), artifact_version=1, checksum=parameter_sha
            ),
            parameters_checksum=parameter_sha,
            evidence_id=uuid4(),
            evidence_checksum=publication_checksum(preview),
            observed_at=preview.observed_at,
            expires_at=preview.expires_at,
        )
        assert permit.tool.binding_id and permit.tool.implementation_digest
        assert permit.tool.input_schema_checksum and permit.tool.output_schema_checksum
        step = TaskAgentApprovalStep(
            step_key=intent.step_key,
            capability=intent.tool,
            binding_id=permit.tool.binding_id,
            implementation_checksum=permit.tool.implementation_digest,
            input_schema_checksum=permit.tool.input_schema_checksum,
            output_schema_checksum=permit.tool.output_schema_checksum,
            parameters_checksum=parameter_sha,
            governance_checksum="a" * 64,
            effect="write",
            risk_level="high",
            tool_operations=3,
            preview=preview_ref,
        )
        subject = TaskAgentApprovalSubject(
            scope=intent.scope,
            task_id=intent.task_id,
            release=intent.release,
            input_revision=intent.input_revision,
            input_digest=intent.input_digest,
            plan_checksum=f.request.plan_checksum,
            task_risk_level="low",
            risk_level="high",
            sources=f.decision_request.inputs.input_references,
            steps=(step,),
        )
        paused = datetime.now(UTC)
        document = TaskAgentApprovalDocument(
            request=f.request,
            subject=subject,
            parameters=(
                TaskAgentApprovalParameters(
                    step_key=intent.step_key,
                    parameters_json=assembly_bytes(
                        intent.parameters.model_dump(mode="json")
                    ).decode(),
                ),
            ),
            binding=f.d.binding,
            prepared_at=paused,
        )
        resumed = paused + timedelta(microseconds=1)
        credit = (f.request.decision.inputs.deadline - paused) // timedelta(microseconds=1)
        identity = uuid4()
        execution = TaskAgentApprovalExecution(
            approval_id=identity,
            round=1,
            subject_digest=task_agent_approval_subject_checksum(document, identity),
            preparation_operation_id=uuid4(),
            preparation_checksum=publication_checksum(document),
            plan_checksum=subject.plan_checksum,
            child_workflow_id="synthetic.publication.approval",
            child_run_id="synthetic",
            outcome_checksum="e" * 64,
            original_deadline=f.request.decision.inputs.deadline,
            approval_deadline=f.request.deadline_at,
            paused_at=paused,
            resumed_at=resumed,
            remaining_microseconds=credit,
            deadline=resumed + timedelta(microseconds=credit),
        )
        self.authority.permit = replace(
            permit,
            preview=preview,
            approval_document=document,
            approval_execution=execution,
            preview_reference=preview_ref,
        )
