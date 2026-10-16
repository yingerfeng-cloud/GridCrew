"""Execute the fixed File Skill from a real nested Tool result; no Task state authority."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.platform_skills import verify_file
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.file_tool_dispatches import FILE_TOOL_BINDING
from gridcrew_contracts.platform_skills import (
    FILE_SKILL_BINDING,
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt
from gridcrew_persistence.capability_attempts import (
    CapabilityAttemptAdmission,
    SqlCapabilityAttempts,
)
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_models import SkillRun
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task


class _FileChild:
    def __init__(self, parameters: FileInspectionInput, output: FileInspectionOutput) -> None:
        self.parameters, self.output, self.calls = parameters, output, 0

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        if request != self.parameters or self.calls:
            raise InvalidMutation("File Skill needs its one exact verified child result")
        self.calls += 1
        return self.output

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        raise InvalidMutation("File Skill cannot execute a document Tool")


def _request(request: TaskAgentStepRequest) -> TaskAgentStepRequest:
    request = TaskAgentStepRequest.model_validate(request.model_dump())
    if request.step.capability.kind != "skill" or request.step.tool_operations != 1:
        raise InvalidMutation("File Skill requires its one actual nested Tool")
    return request


class SqlFileSkillResults(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        checks: SqlCapabilityCallChecks,
        attempts: SqlCapabilityAttempts,
        native: NativeTaskAgentAttemptVerifier,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        outputs: SqlTaskCapabilityOutputs,
        binding: DeploymentBinding,
    ) -> None:
        if (
            binding.kind,
            binding.binding_id,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ) != (
            AssetKind.SKILL,
            FILE_SKILL_BINDING,
            payload_checksum(FileInspectionInput.model_json_schema()),
            payload_checksum(FileVerificationOutput.model_json_schema()),
        ):
            raise ValueError("File Skill requires its deployed typed binding")
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="file-skill-result",
            output_title="M3 file Skill output",
            output_filename="file-skill-result.json",
        )
        self._checks, self._attempts, self._native, self._outputs, self._binding = (
            checks,
            attempts,
            native,
            outputs,
            binding,
        )

    async def _check(
        self, request: TaskAgentStepRequest
    ) -> tuple[CheckedCapabilityCall, TaskAgentNestedToolRequest]:
        checked = await self._checks.check(request)
        if type(checked.parameters) is not FileInspectionInput or checked.environment is not None:
            raise InvalidMutation("Only the deployed local File Skill is supported")
        version = await self._checks._registry.get_version(
            checked.subject,
            AssetKind.SKILL,
            checked.capability.object_id,
            checked.capability.version,
        )
        if version.definition.binding != self._binding:
            raise InvalidMutation("File Skill differs from its fixed deployed implementation")
        children = version.definition.dependencies
        if (
            len(children) != 1
            or children[0].binding_id != FILE_TOOL_BINDING
            or children[0].reference.kind != AssetKind.TOOL
        ):
            raise InvalidMutation("File Skill requires its exact direct file Tool dependency")
        nested = TaskAgentNestedToolRequest(
            parent=request,
            tool=AssetVersionContract.model_validate(children[0].reference.to_payload()),
        )
        return checked, nested

    async def _current(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        admitted: CapabilityAttemptAdmission,
        checked: CheckedCapabilityCall,
    ) -> TaskAgentNativeAttempt:
        c = request.decision.inputs.context
        op_id, digest = capability_operation_id(request), capability_request_hash(request)
        root = await session.scalar(
            select(SkillRun).where(
                SkillRun.tenant_id == c.scope.tenant_id, SkillRun.id == admitted.registration_id
            )
        )
        operation = await session.scalar(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == op_id,
            )
            .with_for_update()
        )
        attempt = await session.scalar(
            select(SkillAttempt).where(
                SkillAttempt.tenant_id == c.scope.tenant_id, SkillAttempt.id == admitted.attempt_id
            )
        )
        candidate = request.decision.cognition.decision
        ref = request.step.capability
        if (
            root is None
            or operation is None
            or attempt is None
            or candidate is None
            or (
                root.id,
                root.operation_id,
                root.request_hash,
                root.snapshot,
                root.task_id,
                root.release_id,
                root.organization_id,
                root.workspace_id,
                root.capability_id,
                root.capability_version,
                root.created_by,
                root.decision_evidence_id,
                attempt.registration_id,
                attempt.task_id,
                attempt.number,
                attempt.admitted_by,
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
                operation.state,
                operation.attempt_count,
            )
            != (
                uuid5(op_id, "registration"),
                op_id,
                digest,
                request.model_dump(mode="json"),
                c.owner_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                ref.object_id,
                ref.version,
                c.actor_principal_id,
                candidate.evidence_id,
                root.id,
                c.owner_id,
                admitted.number,
                c.actor_principal_id,
                c.owner_id,
                "skill_run",
                "skill",
                ref.object_id,
                digest,
                "claimed",
                admitted.number,
            )
        ):
            raise IdempotencyConflict("File Skill lost its current original pending admission")
        await self._checks._registrations._source.read(request)
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None:
            raise InvalidMutation("File Skill requires its concrete Task")
        binding = await _binding(session, task, request.decision.inputs, "reuse")
        native = TaskAgentNativeAttempt.model_validate(
            (await self._native.native_attempt(binding, request)).model_dump()
        )
        checksum = payload_checksum(native.model_dump(mode="json"))
        if (
            native.binding != binding
            or native.request_checksum != task_step_request_checksum(request)
            or (
                attempt.id,
                attempt.snapshot,
                attempt.checksum,
                attempt.namespace,
                attempt.workflow_id,
                attempt.native_run_id,
                attempt.run_generation,
                attempt.native_activity_id,
                attempt.native_attempt,
            )
            != (
                uuid5(root.id, checksum),
                native.model_dump(mode="json"),
                checksum,
                binding.namespace,
                binding.workflow_id,
                binding.run_id,
                binding.run_generation,
                native.activity_id,
                native.attempt,
            )
        ):
            raise IdempotencyConflict(
                "File Skill native identity differs from its actual admitted attempt"
            )
        if await self._checks._current(session, request, checked.parameters) != checked:
            raise InvalidMutation(
                "File Skill permissions or input changed during native verification"
            )
        return native

    async def execution_timeout(self, request: TaskAgentStepRequest) -> int:
        checked, _ = await self._check(_request(request))
        return checked.timeout_seconds

    async def prepare(self, request: TaskAgentStepRequest) -> TaskAgentNestedToolRequest:
        request = _request(request)
        checked, nested = await self._check(request)
        await self._checks._registrations.register(request)
        admitted = await self._attempts.admit(request)
        async with self._sessions() as session:
            await self._current(session, request, admitted, checked)
            await self._checks._nested.current(session, nested)
        return nested

    async def capture(
        self, request: TaskAgentStepRequest, child: TaskAgentReceipt
    ) -> TaskAgentReceipt:
        request = _request(request)
        checked, nested = await self._check(request)
        previous = await self.reuse(request)
        if previous is not None:
            async with self._sessions() as session:
                row = await session.scalar(
                    select(SkillRunResult).where(
                        SkillRunResult.tenant_id == checked.subject.tenant_id,
                        SkillRunResult.id == previous.execution_id,
                    )
                )
            if row is None or CapabilityResultDocument.model_validate(
                row.body
            ).child_result_ids != (child.execution_id,):
                raise IdempotencyConflict(
                    "File Skill already has a different concrete child result"
                )
            await self._outputs.read_result(nested, child)
            return previous
        # Requires the already prepared concrete Skill root; never synthesize a Tool fact.
        admitted = await self._attempts.admit(request)
        recorded_at = datetime.now(UTC)

        async def verify(session: AsyncSession) -> CapabilityResultOrigin:
            native = await self._current(session, request, admitted, checked)
            value = await self._outputs.read_result(nested, child)
            if not isinstance(value, FileInspectionOutput) or not isinstance(
                checked.parameters, FileInspectionInput
            ):
                raise InvalidMutation(
                    "File Skill child does not satisfy its real typed Tool contract"
                )
            tools = _FileChild(checked.parameters, value)
            output = await verify_file(checked.parameters, tools)
            if tools.calls != 1:
                raise InvalidMutation("File Skill did not consume exactly one concrete Tool result")
            if await self._current(session, request, admitted, checked) != native:
                raise IdempotencyConflict("File Skill attempt changed while computing its output")
            return CapabilityResultOrigin(
                kind="skill_run",
                registration_id=admitted.registration_id,
                attempt_id=admitted.attempt_id,
                task_id=request.decision.inputs.context.owner_id,
                capability=request.step.capability,
                request_checksum=capability_request_hash(request),
                parameter_checksum=checked.parameter_checksum,
                implementation_digest=self._binding.implementation_digest,
                output_schema_checksum=self._binding.output_schema_checksum,
                native_attempt=native,
                actor_principal_id=checked.context.principal_id,
                recorded_at=recorded_at,
                output=output,
                child_result_ids=(child.execution_id,),
            )

        return await self._publish(request, verify)

    async def reuse(self, request: TaskAgentStepRequest) -> TaskAgentReceipt | None:
        request = _request(request)
        await self._check(request)
        c = request.decision.inputs.context
        async with self._sessions() as session:
            previous = await session.scalar(
                select(SkillRunResult)
                .where(
                    SkillRunResult.tenant_id == c.scope.tenant_id,
                    SkillRunResult.registration_id
                    == uuid5(capability_operation_id(request), "registration"),
                    SkillRunResult.task_id == c.owner_id,
                )
                .order_by(SkillRunResult.created_at, SkillRunResult.id)
                .limit(1)
            )
        if previous is None:
            return None
        doc = CapabilityResultDocument.model_validate(previous.body)
        receipt = TaskAgentReceipt(
            execution_id=previous.id,
            step_key=request.step.step_key,
            capability=doc.capability,
            output=doc.output,
            evidence_id=previous.evidence_id,
            evidence_checksum=previous.checksum,
            tool_operations=1,
        )
        await self._outputs.read_result(request, receipt)
        return receipt
