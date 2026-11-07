"""Shared publication for fixed platform Skills; no raw output or Task state authority."""

from datetime import UTC, datetime
from typing import ClassVar, Literal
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
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import (
    DOCUMENT_FACT_SKILL_BINDING,
    DocumentFactsInput,
    DocumentFactsOutput,
)
from gridcrew_contracts.document_tool_dispatches import DOCUMENT_TOOL_BINDING
from gridcrew_contracts.file_tool_dispatches import FILE_TOOL_BINDING
from gridcrew_contracts.platform_skills import (
    CITATION_SKILL_BINDING,
    FILE_SKILL_BINDING,
    DocumentCitationInput,
    DocumentCitationOutput,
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
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs, _Read
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


class _VerifiedChild:
    """A single already-authorized typed result; cannot invoke another Tool or network."""

    def __init__(
        self,
        parameters: FileInspectionInput | DocumentReadInput,
        output: FileInspectionOutput | DocumentReadOutput,
    ) -> None:
        self.parameters, self.output, self.calls = parameters, output, 0

    def _consume(self, request: FrozenContract) -> None:
        if request != self.parameters or self.calls:
            raise InvalidMutation("Skill needs its one exact verified child result")
        self.calls += 1

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        self._consume(request)
        if not isinstance(self.output, FileInspectionOutput):
            raise InvalidMutation("Citation Skill cannot consume a file Tool")
        return self.output

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        self._consume(request)
        if not isinstance(self.output, DocumentReadOutput):
            raise InvalidMutation("File Skill cannot consume a document Tool")
        return self.output


def _request(request: TaskAgentStepRequest) -> TaskAgentStepRequest:
    request = TaskAgentStepRequest.model_validate(request.model_dump())
    if request.step.capability.kind != "skill" or request.step.tool_operations != 1:
        raise InvalidMutation("Platform Skill requires its one actual nested Tool")
    return request


class _SqlPlatformSkillResults(SqlCapabilityResultPublication):
    _profile: ClassVar[Literal["file", "citation", "facts"]]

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
        self._input_type: type[FrozenContract]
        self._output_type: type[FrozenContract]
        self._tool_id: str
        if self._profile == "file":
            self._input_type, self._output_type = FileInspectionInput, FileVerificationOutput
            skill_id, self._tool_id, self._label = (
                FILE_SKILL_BINDING,
                FILE_TOOL_BINDING,
                "File Skill",
            )
        elif self._profile == "citation":
            self._input_type, self._output_type = DocumentCitationInput, DocumentCitationOutput
            skill_id, self._tool_id, self._label = (
                CITATION_SKILL_BINDING,
                DOCUMENT_TOOL_BINDING,
                "Citation Skill",
            )
        elif self._profile == "facts":
            self._input_type, self._output_type = DocumentFactsInput, DocumentFactsOutput
            skill_id, self._tool_id, self._label = (
                DOCUMENT_FACT_SKILL_BINDING,
                DOCUMENT_TOOL_BINDING,
                "Document fact Skill",
            )
        else:
            raise ValueError("Only fixed platform Skill profiles are supported")
        if (
            binding.kind,
            binding.binding_id,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ) != (
            AssetKind.SKILL,
            skill_id,
            payload_checksum(self._input_type.model_json_schema()),
            payload_checksum(self._output_type.model_json_schema()),
        ):
            raise ValueError(f"{self._label} requires its deployed typed binding")
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key=self._profile + "-skill-result",
            output_title="M3 " + self._profile + " Skill output",
            output_filename=self._profile + "-skill-result.json",
        )
        self._checks, self._attempts, self._native, self._outputs, self._binding = (
            checks,
            attempts,
            native,
            outputs,
            binding,
        )

    async def _check(
        self,
        request: TaskAgentStepRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> tuple[CheckedCapabilityCall, TaskAgentNestedToolRequest]:
        checked = await self._checks.check(request, _source=_source, _states=_states)
        return await self._check_enrollment(request, checked)

    async def _check_enrollment(
        self, request: TaskAgentStepRequest, checked: CheckedCapabilityCall
    ) -> tuple[CheckedCapabilityCall, TaskAgentNestedToolRequest]:
        if type(checked.parameters) is not self._input_type or (checked.environment is None) != (
            self._profile == "file"
        ):
            raise InvalidMutation(f"{self._label} requires its actual typed input and environment")
        if isinstance(checked.parameters, DocumentCitationInput) and (
            checked.parameters.end_line < checked.parameters.start_line
            or checked.parameters.end_line - checked.parameters.start_line >= 64
        ):
            raise InvalidMutation("Citation Skill line range is outside its fixed contract")
        version = await self._checks._registry.get_version(
            checked.subject,
            AssetKind.SKILL,
            checked.capability.object_id,
            checked.capability.version,
        )
        if version.definition.binding != self._binding:
            raise InvalidMutation(f"{self._label} differs from its fixed deployed implementation")
        children = version.definition.dependencies
        if (
            len(children) != 1
            or children[0].binding_id != self._tool_id
            or children[0].reference.kind != AssetKind.TOOL
        ):
            raise InvalidMutation(f"{self._label} requires its exact direct Tool dependency")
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
        *,
        _source: TaskAgentStepSourceRead | None = None,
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
            raise IdempotencyConflict(f"{self._label} lost its current original pending admission")
        await (_source or self._checks._registrations._source.read)(request)
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None:
            raise InvalidMutation(f"{self._label} requires its concrete Task")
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
                f"{self._label} native identity differs from its actual admitted attempt"
            )
        if await self._checks._current(session, request, checked.parameters) != checked:
            raise InvalidMutation(
                f"{self._label} permissions or input changed during native verification"
            )
        return native

    async def execution_timeout(self, request: TaskAgentStepRequest) -> int:
        # Selecting the outer timer returns no result or execution permit.
        # prepare and every later effect still validate the complete source.
        return await self._checks.execution_timeout(_request(request))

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
                    f"{self._label} already has a different concrete child result"
                )
            await self._outputs.read_result(nested, child)
            return previous
        # Requires the already prepared concrete Skill root; never synthesize a Tool fact.
        admitted = await self._attempts.admit(request)
        recorded_at = datetime.now(UTC)

        outputs, checks = self._outputs, self._checks

        def require_binding() -> None:
            if self._outputs is not outputs or self._checks is not checks:
                raise InvalidMutation("Skill result readers changed during validation")

        async def read(
            session: AsyncSession,
            source: TaskAgentStepSourceRead | None = None,
            states: list[_Read] | None = None,
        ) -> CapabilityResultOrigin:
            native = await self._current(session, request, admitted, checked, _source=source)
            value = await outputs.read_result(nested, child, _source=source, _states=states)
            output = await self._compute(checked.parameters, value)
            if await self._current(session, request, admitted, checked, _source=source) != native:
                raise IdempotencyConflict(
                    f"{self._label} attempt changed while computing its output"
                )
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

        async def verify(session: AsyncSession) -> CapabilityResultOrigin:
            # Each callback finishes its own read before _publish can write.
            # The two publication callbacks never share a source projection.
            async with outputs._validation_scope(request, checks, require_binding) as scope:
                if scope is None:
                    return await read(session)
                origin = await read(session, scope.read, scope.states)

                async def refresh() -> None:
                    if (
                        await self._current(session, request, admitted, checked, _source=scope.read)
                        != origin.native_attempt
                    ):
                        raise IdempotencyConflict(
                            f"{self._label} attempt changed during complete source proof"
                        )

                await scope.finish(refresh)
                return origin

        return await self._publish(request, verify)

    async def _compute(self, parameters: FrozenContract, value: FrozenContract) -> FrozenContract:
        if (
            self._profile == "file"
            and isinstance(parameters, FileInspectionInput)
            and isinstance(value, FileInspectionOutput)
        ):
            tools = _VerifiedChild(parameters, value)
            output: FrozenContract = await verify_file(parameters, tools)
        elif (
            self._profile == "citation"
            and isinstance(parameters, DocumentCitationInput)
            and isinstance(value, DocumentReadOutput)
        ):
            tools = _VerifiedChild(parameters.document, value)
            output = await cite_document(parameters, tools)
        elif (
            self._profile == "facts"
            and isinstance(parameters, DocumentFactsInput)
            and isinstance(value, DocumentReadOutput)
        ):
            tools = _VerifiedChild(parameters.document, value)
            output = await extract_document_facts(parameters, tools)
        else:
            raise InvalidMutation(
                f"{self._label} child does not satisfy its real typed Tool contract"
            )
        if tools.calls != 1:
            raise InvalidMutation(f"{self._label} did not consume exactly one concrete Tool result")
        return output

    async def reuse(self, request: TaskAgentStepRequest) -> TaskAgentReceipt | None:
        request = _request(request)
        c = request.decision.inputs.context
        async with self._sessions() as session:
            # Absence is no execution permit. Keep this scoped lookup before the
            # complete result/source reconstruction; prepare still checks before I/O.
            await self._checks._registrations._authorize(session, request)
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
        outputs, checks = self._outputs, self._checks

        def require_binding() -> None:
            if self._outputs is not outputs or self._checks is not checks:
                raise InvalidMutation("Skill result readers changed during reuse")

        async def read(
            source: TaskAgentStepSourceRead | None = None, states: list[_Read] | None = None
        ) -> tuple[TaskAgentReceipt, CheckedCapabilityCall, TaskAgentNestedToolRequest]:
            checked, nested = (
                await self._check(request)
                if source is None
                else await self._check(request, _source=source, _states=states)
            )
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
            await outputs.read_result(request, receipt, _source=source, _states=states)
            return receipt, checked, nested

        async with outputs._validation_scope(request, checks, require_binding) as scope:
            if scope is None:
                return (await read())[0]
            receipt, checked, nested = await read(scope.read, scope.states)

            async def refresh() -> None:
                async with self._sessions() as session:
                    current = await checks._current(session, request, checked.parameters)
                if current != checked or await self._check_enrollment(request, current) != (
                    checked,
                    nested,
                ):
                    raise InvalidMutation("Skill result source changed during reuse")

            await scope.finish(refresh)
            return receipt
