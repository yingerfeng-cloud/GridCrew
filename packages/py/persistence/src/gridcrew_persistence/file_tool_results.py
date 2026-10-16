"""Actual file observation source checks over shared controlled result publication."""

from datetime import UTC, datetime, timedelta
from uuid import uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.task_file_tools import FileToolObservation, FileToolRequest
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_agent import TaskAgentReceipt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches, _identity, _request


class SqlFileToolResults(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        dispatches: SqlFileToolDispatches,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        outputs: SqlTaskCapabilityOutputs,
    ) -> None:
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="file-result",
            output_title="M3 file Tool output",
            output_filename="file-result.json",
        )
        self._dispatches, self._outputs = dispatches, outputs

    async def capture(self, observation: FileToolObservation) -> TaskAgentReceipt:
        request = _request(observation.dispatch.request)
        async with self._sessions() as session:
            document = await self._dispatches.recorded(session, observation.dispatch)
        output = FileInspectionOutput.model_validate(observation.output.model_dump())
        parameters = document.parameters
        observed_at = observation.observed_at
        if (
            not isinstance(observed_at, datetime)
            or observed_at.tzinfo is None
            or observed_at < document.dispatched_at
            or observed_at > datetime.now(UTC) + timedelta(seconds=1)
            or (output.artifact, output.media_type, output.size_bytes, output.json_valid)
            != (
                parameters.artifact,
                parameters.expected_media_type,
                parameters.expected_size_bytes,
                True if parameters.expected_media_type == "application/json" else None,
            )
            or not output.line_count <= output.character_count <= output.size_bytes
        ):
            raise InvalidMutation("File observation differs from its exact dispatched input")

        async def verify(session: AsyncSession) -> CapabilityResultOrigin:
            if await self._dispatches.recorded(session, observation.dispatch) != document:
                raise IdempotencyConflict("File dispatch changed during result publication")
            return CapabilityResultOrigin(
                kind="tool_call",
                registration_id=document.registration_id,
                attempt_id=document.attempt_id,
                task_id=document.task_id,
                capability=document.capability,
                request_checksum=document.request_checksum,
                parameter_checksum=document.parameter_checksum,
                implementation_digest=document.implementation_digest,
                output_schema_checksum=document.output_schema_checksum,
                native_attempt=document.native_attempt,
                actor_principal_id=document.actor_principal_id,
                recorded_at=observed_at,
                output=output,
            )

        return await self._publish(request, verify)

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None:
        request = _request(request)
        await self._dispatches._check(request)
        parent, operation_id, _ = _identity(request)
        c = parent.decision.inputs.context
        async with self._sessions() as session:
            previous = await session.scalar(
                select(ToolCallResult)
                .where(
                    ToolCallResult.tenant_id == c.scope.tenant_id,
                    ToolCallResult.registration_id == uuid5(operation_id, "registration"),
                    ToolCallResult.task_id == c.owner_id,
                )
                .order_by(ToolCallResult.created_at, ToolCallResult.id)
                .limit(1)
            )
        if previous is None:
            return None
        doc = CapabilityResultDocument.model_validate(previous.body)
        receipt = TaskAgentReceipt(
            execution_id=previous.id,
            step_key=parent.step.step_key,
            capability=doc.capability,
            output=doc.output,
            evidence_id=previous.evidence_id,
            evidence_checksum=previous.checksum,
            tool_operations=1,
        )
        await self._outputs.read_result(request, receipt)
        return receipt
