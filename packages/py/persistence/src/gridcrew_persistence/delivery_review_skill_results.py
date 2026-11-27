"""Publish a pure review only from the exact two reauthorized original read results."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.delivery_review import review_delivery
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.delivery_review import (
    DELIVERY_REVIEW_SKILL_BINDING,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs, _Read
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.skill_admission import verify_skill_current
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


class SqlDeliveryReviewSkillResults(SqlCapabilityResultPublication):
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
            DELIVERY_REVIEW_SKILL_BINDING,
            payload_checksum(DeliveryReviewInput.model_json_schema()),
            payload_checksum(DeliveryReviewOutput.model_json_schema()),
        ):
            raise ValueError("Delivery review requires its exact deployed typed binding")
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="delivery-review-skill-result",
            output_title="Delivery review over actual source receipts",
            output_filename="delivery-review.json",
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
    ) -> CheckedCapabilityCall:
        if request.step.capability.kind != "skill" or request.step.tool_operations != 0:
            raise InvalidMutation("Pure review cannot declare or issue additional Tool operations")
        checked = (
            await self._checks.check(request)
            if _source is None
            else await self._checks.check(request, _source=_source, _states=_states)
        )
        return await self._check_enrollment(request, checked)

    async def _check_enrollment(
        self, request: TaskAgentStepRequest, checked: CheckedCapabilityCall
    ) -> CheckedCapabilityCall:
        parameters = checked.parameters
        if type(parameters) is not DeliveryReviewInput:
            raise InvalidMutation("Review requires its exact typed source parameters")
        keys = {parameters.delivery_step, parameters.source_step}
        if keys != set(request.step.depends_on) or keys != {
            r.step_key for r in request.dependencies
        }:
            raise InvalidMutation("Review source keys must be its exact original dependencies")
        version = await self._checks._registry.get_version(
            checked.subject,
            AssetKind.SKILL,
            checked.capability.object_id,
            checked.capability.version,
        )
        if version.definition.binding != self._binding or version.definition.dependencies:
            raise InvalidMutation("Pure review binding cannot acquire external Tool dependencies")
        return checked

    async def execution_timeout(self, request: TaskAgentStepRequest) -> int:
        return await self._checks.execution_timeout(request)

    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        request = TaskAgentStepRequest.model_validate_json(request.model_dump_json(), strict=True)
        previous = await self.reuse(request)
        if previous is not None:
            return previous
        checked = await self._check(request)
        await self._checks._registrations.register(request)
        admitted = await self._attempts.admit(request)
        recorded_at = datetime.now(UTC)

        outputs, checks = self._outputs, self._checks

        def require_binding() -> None:
            if self._outputs is not outputs or self._checks is not checks:
                raise InvalidMutation("Review result readers changed during validation")

        async def read(
            session: AsyncSession,
            source: TaskAgentStepSourceRead | None = None,
            states: list[_Read] | None = None,
        ) -> CapabilityResultOrigin:
            native = await verify_skill_current(
                session,
                request,
                admitted,
                checked,
                checks=checks,
                native_verifier=self._native,
                label="Delivery review Skill",
                _source=source,
            )

            async def read_inputs() -> dict[str, FrozenContract]:
                if source is None or checks._outputs is not outputs:
                    current = await self._check(request)
                    values = await outputs.read(request)
                else:
                    graph = await outputs.checked_read(request, _source=source, _states=states)
                    values = graph.values
                    parameters = graph.source.decision.materialize(request.step.step_key, values)
                    async with checks._sessions() as fresh:
                        current = await checks._current(fresh, request, parameters)
                    await self._check_enrollment(request, current)
                if current != checked:
                    raise InvalidMutation("Review source or permissions changed during computation")
                return values

            prior = await read_inputs()
            assert isinstance(checked.parameters, DeliveryReviewInput)
            output = await review_delivery(checked.parameters, prior)
            if await read_inputs() != prior:
                raise InvalidMutation("Review dependencies changed while computing its result")
            if (
                await verify_skill_current(
                    session,
                    request,
                    admitted,
                    checked,
                    checks=checks,
                    native_verifier=self._native,
                    label="Delivery review Skill",
                    _source=source,
                )
                != native
            ):
                raise InvalidMutation("Review lost its current admitted native attempt")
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
                tool_operations=0,
            )

        async def verify(session: AsyncSession) -> CapabilityResultOrigin:
            # Complete each read before _publish writes. The callbacks share no
            # projection, and every result/permission/native fence remains live.
            async with outputs._validation_scope(request, checks, require_binding) as scope:
                if scope is None:
                    return await read(session)
                origin = await read(session, scope.read, scope.states)

                async def refresh() -> None:
                    if (
                        await verify_skill_current(
                            session,
                            request,
                            admitted,
                            checked,
                            checks=checks,
                            native_verifier=self._native,
                            label="Delivery review Skill",
                            _source=scope.read,
                        )
                        != origin.native_attempt
                        or await self._check_enrollment(request, checked) != checked
                    ):
                        raise InvalidMutation("Review changed during its complete source proof")

                await scope.finish(refresh)
                return origin

        return await self._publish(request, verify)

    async def reuse(self, request: TaskAgentStepRequest) -> TaskAgentReceipt | None:
        c = request.decision.inputs.context
        async with self._sessions() as session:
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
                raise InvalidMutation("Review result readers changed during reuse")

        async def read(
            source: TaskAgentStepSourceRead | None = None, states: list[_Read] | None = None
        ) -> tuple[TaskAgentReceipt, CheckedCapabilityCall]:
            checked = (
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
                tool_operations=0,
            )
            await outputs.read_result(request, receipt, _source=source, _states=states)
            return receipt, checked

        async with outputs._validation_scope(request, checks, require_binding) as scope:
            if scope is None:
                return (await read())[0]
            receipt, checked = await read(scope.read, scope.states)

            async def refresh() -> None:
                async with self._sessions() as session:
                    current = await checks._current(session, request, checked.parameters)
                if current != checked or await self._check_enrollment(request, current) != checked:
                    raise InvalidMutation("Review result source changed during reuse")

            await scope.finish(refresh)
            return receipt
