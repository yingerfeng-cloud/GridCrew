"""Scoped current reads and immutable fact fences for historical model costs."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.artifacts import _evidence_record
from gridcrew_persistence.evaluation_model_sources import (
    SqlEvaluationModelSources,
    _EvidenceReads,
    _value,
)
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.model_budget_models import ModelBudgetAccount
from gridcrew_persistence.models import Evidence


def cost_rows_checksum(rows: tuple[Any, ...], *, original_v58: bool = False) -> str:
    if original_v58 and any(
        isinstance(row, EvaluationCaseTask) and row.start_required is not True for row in rows
    ):
        raise InvalidMutation("Historical V58 cost source has a non-original assignment")
    return payload_checksum(
        [
            {
                k: str(getattr(r, k))
                if isinstance(getattr(r, k), Decimal)
                else _value(getattr(r, k))
                for k in r.__mapper__.column_attrs.keys()
                if not (
                    (isinstance(r, ModelBudgetAccount) and k in {"held_amount", "settled_amount"})
                    or (
                        original_v58 and isinstance(r, EvaluationCaseTask) and k == "start_required"
                    )
                )
            }
            for r in rows
        ]
    )


@dataclass
class CostReads:
    models: SqlEvaluationModelSources
    subject: AuthorizationSubject
    scope: AssetScopeContract
    original_v58: bool = False
    watched: list[tuple[Select[Any], str]] = field(default_factory=list)
    targets: list[tuple[AuthorizationRequest, ResourceAttributes]] = field(default_factory=list)
    artifacts: dict[UUID, ArtifactRecord] = field(default_factory=dict)
    evidence_reads: _EvidenceReads = field(init=False)

    def __post_init__(self) -> None:
        self.evidence_reads = _EvidenceReads(self.models._artifacts, self.subject)

    async def many(self, session: AsyncSession, query: Select[Any], bound: int) -> tuple[Any, ...]:
        query = query.limit(bound + 1).execution_options(populate_existing=True)
        rows = tuple(await session.scalars(query))
        if len(rows) > bound or len(self.watched) >= 8192:
            raise InvalidMutation("Historical cost facts exceed their complete bounded source")
        self.watched.append((query, cost_rows_checksum(rows, original_v58=self.original_v58)))
        return rows

    async def one(self, session: AsyncSession, query: Select[Any], *, required: bool = True) -> Any:
        rows = await self.many(session, query, 1)
        if not rows:
            if required:
                raise InvalidMutation("Historical cost has a missing original source fact")
            return None
        return rows[0]

    async def evidence(
        self, session: AsyncSession, identity: UUID, *, required: bool = True
    ) -> Evidence | None:
        row = await self.one(
            session,
            select(Evidence).where(
                Evidence.tenant_id == self.subject.tenant_id,
                Evidence.id == identity,
            ),
            required=required,
        )
        if row is None:
            return None
        current = await self.evidence_reads.get_evidence(self.subject, identity)
        if current != _evidence_record(row):
            raise InvalidMutation("Historical cost Evidence differs from its actual scoped read")
        self.targets.append(
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value,
                    "evidence",
                    identity,
                    ResourceScope(row.tenant_id, row.organization_id, row.workspace_id),
                ),
                ResourceAttributes(status="active"),
            )
        )
        return cast(Evidence, row)

    async def artifact(self, identity: UUID) -> ArtifactRecord:
        result = await self.models._artifacts.get_artifact(self.subject, identity)
        if (result.tenant_id, result.organization_id, result.workspace_id, result.status) != (
            self.scope.tenant_id,
            self.scope.organization_id,
            self.scope.workspace_id,
            "active",
        ):
            raise InvalidMutation("Historical statement Artifact belongs to another current scope")
        if identity in self.artifacts and self.artifacts[identity] != result:
            raise InvalidMutation("Historical statement Artifact changed during reads")
        self.artifacts[identity] = result
        for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
            self.targets.append(
                (
                    AuthorizationRequest(
                        action.value,
                        "artifact",
                        identity,
                        ResourceScope(
                            result.tenant_id, result.organization_id, result.workspace_id
                        ),
                    ),
                    ResourceAttributes(status="active"),
                )
            )
        return result

    async def recheck(self, session: AsyncSession) -> None:
        await self.evidence_reads.recheck()
        for identity in tuple(self.artifacts):
            await self.artifact(identity)
        for query, checksum in self.watched:
            if (
                cost_rows_checksum(
                    tuple(await session.scalars(query)), original_v58=self.original_v58
                )
                != checksum
            ):
                raise InvalidMutation("Historical cost facts changed after source I/O")

    def checksum(self) -> str:
        return payload_checksum(
            {
                "rows": [stamp for _, stamp in self.watched],
                "evidence": {str(k): v for k, v in self.evidence_reads.stamps.items()},
            }
        )
