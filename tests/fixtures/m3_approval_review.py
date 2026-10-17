"""Real recorded-subject readers with explicit SQL/IAM/registry/Artifact metadata doubles."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_application import (
    ApprovalRoundRecord,
    AuthorizationService,
    AuthorizationSubject,
    CommandReceiptRecord,
    TaskCommandService,
    TaskCommandStore,
    TaskRecord,
    TaskStore,
)
from gridcrew_domain import ActorType
from gridcrew_persistence.models import Artifact, ArtifactVersion
from gridcrew_persistence.task_approval_reviews import SqlTaskApprovalReviews
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approval_round import ApprovalRoundFixture, RoundAuthorization


class ApprovalReviewFixture(ApprovalRoundFixture):
    artifact_rows: dict[UUID, Artifact]
    artifact_versions: dict[tuple[UUID, int], ArtifactVersion]
    viewer: AuthorizationSubject
    reviews: SqlTaskApprovalReviews
    review_service: TaskCommandService
    review_command_values: list[dict[str, Any]]

    @classmethod
    async def review(cls, monkeypatch: pytest.MonkeyPatch) -> "ApprovalReviewFixture":
        f = cast(ApprovalReviewFixture, await cls.create(monkeypatch))
        await f.open_round()
        f.artifact_rows = {}
        f.artifact_versions = {}
        for index, ref in enumerate(f.decision_request.inputs.input_references):
            f.artifact_rows[ref.artifact_id] = Artifact(
                id=ref.artifact_id,
                tenant_id=f.task.tenant_id,
                workspace_id=f.task.workspace_id,
                title=f"合成审批资料 {index}",
                status="active",
            )
            f.artifact_versions[ref.artifact_id, ref.artifact_version] = ArtifactVersion(
                tenant_id=f.task.tenant_id,
                artifact_id=ref.artifact_id,
                version=ref.artifact_version,
                checksum=ref.checksum,
                media_type="text/plain",
                size_bytes=10 + index,
                scan_status="clean",
                storage_status="available",
            )
        f.viewer = replace(
            f.collector, principal_id=f.frame.approver_principal_id, actor_type=ActorType.HUMAN
        )

        async def registry_object(subject: object, kind: object, identity: UUID) -> object:
            return SimpleNamespace(
                id=identity,
                tenant_id=f.task.tenant_id,
                organization_id=f.task.organization_id,
                workspace_id=f.task.workspace_id,
                owner_principal_id=f.task.owner_principal_id,
                status=f.d.status,
            )

        f.d.registry.get_object = AsyncMock(side_effect=registry_object)
        f.reviews = SqlTaskApprovalReviews(
            cast(async_sessionmaker[AsyncSession], f),
            cast(AuthorizationService, RoundAuthorization(f)),
            f.d.checker._registry,
        )
        f.review_command_values = []
        task = TaskRecord(
            id=f.task.id,
            tenant_id=f.task.tenant_id,
            business_key="synthetic-approval-review",
            organization_id=f.task.organization_id,
            workspace_id=f.task.workspace_id,
            requester_principal_id=f.task.requester_principal_id,
            owner_principal_id=f.task.owner_principal_id,
            employee_release_id=f.task.employee_release_id,
            goal="Review a synthetic recorded Agent plan",
            risk_level=f.task.risk_level,
            input_manifest=f.task.input_manifest,
            input_digest=f.task.input_digest,
            version=f.task.version,
            created_at=datetime.now(UTC),
            dispatch_id=UUID(int=111),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        row = f.rounds[f.frame.approval_id, 1]
        approval = ApprovalRoundRecord(
            approval_id=f.frame.approval_id,
            task_id=task.id,
            round=1,
            target_action=row.target_action,
            subject_digest=row.subject_digest,
            risk_level=row.risk_level,
            approver_principal_id=row.approver_principal_id,
            escalation_principal_id=row.escalation_principal_id,
            deadline_at=row.deadline_at,
            status_view="pending",
        )

        async def persist(**values: Any) -> CommandReceiptRecord:
            f.review_command_values.append(values)
            return CommandReceiptRecord(
                tenant_id=task.tenant_id,
                task_id=task.id,
                command_id=values["command_id"],
                command_type="approval_decide",
                target_input_round=None,
                target_approval_round=1,
                phase="persisted",
                result_code=None,
                result_summary={},
                run_id=None,
                run_generation=1,
                accepted_at=None,
                completed_at=None,
                receipt_sequence=1,
            )

        f.review_service = TaskCommandService(
            cast(AuthorizationService, RoundAuthorization(f)),
            cast(TaskStore, SimpleNamespace(get_task=AsyncMock(return_value=task))),
            cast(
                TaskCommandStore,
                SimpleNamespace(
                    get_approval_round=AsyncMock(return_value=approval),
                    persist_command=persist,
                ),
            ),
            approval_reviews=f.reviews,
        )
        return f

    async def scalar(self, query: Any) -> Any:
        entity, params = query.column_descriptions[0].get("entity"), query.compile().params
        if entity is Artifact:
            return self.artifact_rows.get(params["id_1"])
        if entity is ArtifactVersion:
            return self.artifact_versions.get((params["artifact_id_1"], params["version_1"]))
        return await super().scalar(query)
