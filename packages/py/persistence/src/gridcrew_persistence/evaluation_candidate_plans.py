"""Inspect actual qualification and the candidate's pinned template, without writes."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationInspection
from gridcrew_application.execution import ExecutionFactStore
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import PositionTemplateVersion
from gridcrew_persistence.position_blueprints import read_blueprint


class SqlCandidateEvaluationInspector:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], execution: ExecutionFactStore
    ) -> None:
        self._sessions, self._execution = sessions, execution

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, execution: ExecutionFactStore
    ) -> "SqlCandidateEvaluationInspector":
        return cls(async_sessionmaker(engine, expire_on_commit=False), execution)

    async def inspect(
        self, tenant: UUID, candidate: AssemblyCandidateView
    ) -> CandidateEvaluationInspection:
        if candidate.snapshot.scope.tenant_id != tenant:
            raise InvalidMutation("Candidate inspection tenant differs from its snapshot")
        qualified = await self._execution.get_release_qualification(
            tenant,
            candidate.release_id,
            workspace_id=candidate.evaluation_workspace_id,
        )
        position = next(
            v
            for v in candidate.snapshot.dependency_manifest.nodes
            if v.descriptor.reference == candidate.snapshot.content.position
        )
        templates = [
            v.reference for v in position.dependencies if v.reference.kind == "position_template"
        ]
        if len(templates) != 1:
            raise InvalidMutation("Candidate Position requires exactly one pinned template")
        template = templates[0]
        async with self._sessions() as session:
            row = await session.scalar(
                select(PositionTemplateVersion).where(
                    PositionTemplateVersion.tenant_id == tenant,
                    PositionTemplateVersion.template_id == template.object_id,
                    PositionTemplateVersion.version == template.version,
                )
            )
            if (
                row is None
                or row.checksum != template.checksum
                or row.schema_version != template.schema_version
            ):
                raise InvalidMutation(
                    "Pinned candidate Position template is unavailable or changed"
                )
            blueprint = read_blueprint(row)
        return CandidateEvaluationInspection(qualified, blueprint)
