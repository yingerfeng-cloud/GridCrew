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
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_application.task_file_tools_v3 import FileToolObservationV3
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.file_inspection_v3 import FileInspectionOutputV3
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentReceipt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_call_checks import CheckedCapabilityCall
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs, _Read
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.file_content_v3 import recheck_file_output_v3
from gridcrew_persistence.file_tool_dispatches_v3 import (
    SqlFileToolDispatchesV3,
    _identity,
    _request,
)
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


class SqlFileToolResultsV3(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        dispatches: SqlFileToolDispatchesV3,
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
            publication_key="file-result-v3",
            output_title="M3 file Tool V3 output",
            output_filename="file-result-v3.json",
        )
        self._dispatches, self._outputs = dispatches, outputs

    async def capture(self, observation: FileToolObservationV3) -> TaskAgentReceipt:
        request = _request(observation.dispatch.request)
        async with self._sessions() as session:
            document = await self._dispatches.recorded(session, observation.dispatch)
        output = FileInspectionOutputV3.model_validate(observation.output.model_dump())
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
            original = await self._artifacts.download_bounded(
                self._collector,
                parameters.artifact.artifact_id,
                parameters.artifact.artifact_version,
                max_bytes=parameters.expected_size_bytes,
            )
            recheck_file_output_v3(parameters, original, output)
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
        parent, operation_id, _ = _identity(request)
        c = parent.decision.inputs.context
        async with self._sessions() as session:
            # Absence returns no result or execution authority. A present result
            # still requires complete current source and output checks below.
            await self._dispatches._checks._registrations._authorize(session, parent)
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
        outputs, dispatches = self._outputs, self._dispatches
        checks = dispatches._checks

        def require_binding() -> None:
            if (
                self._outputs is not outputs
                or self._dispatches is not dispatches
                or dispatches._checks is not checks
            ):
                raise InvalidMutation("File V3 result readers changed during reuse")

        async def read(
            source: TaskAgentStepSourceRead | None = None, states: list[_Read] | None = None
        ) -> tuple[TaskAgentReceipt, CheckedCapabilityCall]:
            checked = (
                await dispatches._check(request)
                if source is None
                else await dispatches._check(request, _source=source, _states=states)
            )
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
            await outputs.read_result(request, receipt, _source=source, _states=states)
            return receipt, checked

        async with outputs._validation_scope(parent, checks, require_binding) as scope:
            if scope is None:
                return (await read())[0]
            receipt, checked = await read(scope.read, scope.states)

            async def refresh() -> None:
                await dispatches._check_binding(checked)
                async with self._sessions() as session:
                    if isinstance(request, TaskAgentNestedToolRequest):
                        await checks._nested.current(session, request, _source=scope.read)
                    current = await dispatches._refresh(session, request, checked)
                if current != checked:
                    raise InvalidMutation("File V3 result source changed during reuse")

            await scope.finish(refresh)
            return receipt
