"""Atomic preparation/funding facts; this adapter does not send or advance a Task."""

import hashlib
from datetime import UTC, datetime

from gridcrew_application import AuthorizationSubject, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.evaluation_dataset_inputs import has_explicit_request_profile
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_application.model_messages import (
    ModelMessageComposer,
    ModelMessageInputEstimator,
    ModelMessageTokenCounter,
    load_model_autonomy_policy,
)
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelInputTokenEstimate
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    ModelPreparationDocument,
    ModelPreparationFacts,
    read_model_preparation,
)
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_prior_fault_inputs import verify_prior_fault_export
from gridcrew_persistence.evaluation_request_inputs import (
    attach_evaluation_revision_sources,
    classify_task_model_input,
)
from gridcrew_persistence.model_budget import BudgetGrant, SqlModelBudgetLedger
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_call_authority import InputExportProof
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_execution import SqlTaskInputExecutionProof
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.models import ActivityOperation, EmployeeRelease, Task
from gridcrew_persistence.task_input_revisions import ModelInputRevisionReader, read_input_revisions


class SqlModelCallPreparer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        execution: SqlTaskInputExecutionProof,
        admission: SqlTaskModelBudgetAdmission,
        ledger: SqlModelBudgetLedger,
        targets: SqlModelTargetProof,
        artifacts: ArtifactService,
        export: InputExportProof,
        policies: RuntimePolicyService,
        composer: ModelMessageComposer,
        counter: ModelMessageTokenCounter,
        *,
        revisions: ModelInputRevisionReader | None = None,
    ) -> None:
        self._sessions, self._execution, self._admission = sessions, execution, admission
        self._ledger, self._targets = ledger, targets
        self._artifacts, self._export, self._policies = artifacts, export, policies
        self._composer, self._counter = composer, counter
        self._revisions = revisions

    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest:
        return await self._prepare(inputs)

    async def _prepare(
        self,
        inputs: ModelCallInputs,
        *,
        estimator: ModelMessageInputEstimator | None = None,
        composer: ModelMessageComposer | None = None,
        select_by_policy: bool = False,
    ) -> ModelCallRequest:
        # Do not accept a caller-supplied reservation or a forged model_copy value.
        inputs = ModelCallInputs.model_validate(inputs.model_dump())
        c = inputs.context
        tenant, operation_id = c.scope.tenant_id, model_operation_id(inputs)
        request_hash = model_request_hash(inputs)
        async with self._sessions() as session, session.begin():
            # Match the ledger lock order, before operation, funding-pool or account locks.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"model-budget:{tenant}:{operation_id}"},
            )
            task = await session.scalar(
                select(Task).where(Task.tenant_id == tenant, Task.id == c.owner_id)
            )
            if task is None:
                raise InvalidMutation("Model preparation requires its concrete Task")
            native = await self._execution.verify_current_inputs(session, task, inputs)
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == tenant,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            previous = None
            if operation is not None:
                if (
                    operation.task_id != task.id
                    or operation.operation_type != "model_call"
                    or operation.target_type != "employee_release"
                    or operation.target_id != c.release.object_id
                    or operation.request_hash != request_hash
                    or operation.external_receipt is None
                ):
                    raise IdempotencyConflict("Original model preparation is absent or differs")
                try:
                    previous = read_model_preparation(
                        operation.external_receipt, estimated_inputs_enabled=estimator is not None
                    )
                except ValueError:
                    raise IdempotencyConflict(
                        "Original model preparation profile is invalid"
                    ) from None
                if operation.result_digest != payload_checksum(previous.model_dump(mode="json")):
                    raise IdempotencyConflict("Original model preparation checksum differs")
            else:
                operation = ActivityOperation(
                    tenant_id=tenant,
                    operation_id=operation_id,
                    task_id=task.id,
                    operation_type="model_call",
                    target_type="employee_release",
                    target_id=c.release.object_id,
                    request_hash=request_hash,
                    state="claimed",
                    first_run_id=native.run_id,
                    attempt_count=0,
                )
            grant = await self._admission.verify_operation(session, operation)
            if (
                grant.context.tenant_id,
                grant.context.principal_id,
                grant.organization_id,
                grant.workspace_id,
                grant.model_policy_reference,
            ) != (
                tenant,
                c.actor_principal_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                inputs.policy,
            ):
                raise InvalidMutation("Prepared model identity or fixed policy differs")
            policy = grant.model_policy_definition
            if policy is None:
                raise InvalidMutation("Model preparation requires its qualified fixed policy")
            if select_by_policy and not policy.uses_observed_usage:
                estimator, composer = None, None
            if previous is not None and (
                isinstance(previous, EstimatedModelPreparationDocument)
                != policy.uses_observed_usage
            ):
                raise IdempotencyConflict(
                    "Original model preparation differs from its fixed policy"
                )
            if previous is None and policy.uses_observed_usage != (estimator is not None):
                raise InvalidMutation("Model preparation mode differs from its fixed policy")
            if previous is not None and not policy.uses_observed_usage:
                composer = None
            messages = await self._messages(session, inputs, grant, composer=composer)
            if previous is not None:
                recovered = await self._recover(session, inputs, previous, messages)
                if recovered is not None:
                    await self._execution.verify_current_inputs(session, task, inputs)
                    return recovered
                if isinstance(previous, EstimatedModelPreparationDocument) != (
                    estimator is not None
                ):
                    raise IdempotencyConflict("Original unsent model measurement mode differs")
            self._targets.require_preparation_enabled()
            quote = await self._targets.quote(
                session, inputs, grant, pins=previous.quote_pins if previous else None
            )
            counts = []
            for pin in quote.pins if estimator is None else ():
                try:
                    count = ModelInputTokenCount.model_validate(
                        self._counter.count(inputs, pin.target, messages).model_dump()
                    )
                except ValueError:
                    raise InvalidMutation(
                        "Exact model chat count is unavailable or invalid"
                    ) from None
                if (
                    count.request_hash != request_hash
                    or count.target != pin.target
                    or count.messages_checksum != hashlib.sha256(messages).hexdigest()
                    or count.input_token_upper_bound > inputs.max_input_tokens
                ):
                    raise InvalidMutation("Prepared model input count differs or exceeds its cap")
                counts.append(count)
            # A cancellation or input change during reads must roll back the whole preparation.
            await self._execution.verify_current_inputs(session, task, inputs)
            if previous is None:
                session.add(operation)
                await session.flush()
            reservation = await self._ledger.reserve_in_session(
                session, tenant, operation_id, request_hash, quote.amount
            )
            if reservation.state not in {"held", "pending"} or datetime.now(UTC) >= inputs.deadline:
                raise InvalidMutation("Prepared model funds or deadline are no longer valid")
            request = ModelCallRequest(
                **inputs.model_dump(),
                call_key=model_call_key(inputs),
                request_hash=request_hash,
                budget_reservation_id=reservation.id,
            )
            document: ModelPreparationFacts
            if estimator is None:
                document = ModelPreparationDocument(
                    tenant_id=tenant,
                    task_id=task.id,
                    operation_id=operation_id,
                    request_hash=request_hash,
                    reservation_id=reservation.id,
                    amount_cny=reservation.amount,
                    quote_pins=quote.pins,
                    messages_checksum=hashlib.sha256(messages).hexdigest(),
                    counter_profiles=tuple(count.tokenizer_profile for count in counts),
                    count_checksums=tuple(
                        payload_checksum(count.model_dump(mode="json")) for count in counts
                    ),
                )
            else:
                estimates = []
                for pin in quote.pins:
                    try:
                        estimate = ModelInputTokenEstimate.model_validate(
                            estimator.estimate(request, pin.target, messages).model_dump()
                        )
                    except ValueError:
                        raise InvalidMutation("Prepared model input estimate is invalid") from None
                    if (
                        estimate.target != pin.target
                        or estimate.request_hash != request_hash
                        or estimate.messages_checksum != hashlib.sha256(messages).hexdigest()
                        or estimate.estimated_input_tokens > inputs.max_input_tokens
                    ):
                        raise InvalidMutation("Prepared input estimate differs or exceeds its cap")
                    estimates.append(estimate)
                # The estimate uses a genuinely funded request, inside this same transaction.
                # Any refusal, input change or cancellation rolls back its reservation as well.
                await self._execution.verify_current_inputs(session, task, inputs)
                if datetime.now(UTC) >= inputs.deadline:
                    raise InvalidMutation("Estimated model preparation deadline expired")
                document = EstimatedModelPreparationDocument(
                    tenant_id=tenant,
                    task_id=task.id,
                    operation_id=operation_id,
                    request_hash=request_hash,
                    reservation_id=reservation.id,
                    amount_cny=reservation.amount,
                    quote_pins=quote.pins,
                    messages_checksum=hashlib.sha256(messages).hexdigest(),
                    estimate_profiles=tuple(estimate.profile for estimate in estimates),
                    estimate_checksums=tuple(
                        payload_checksum(estimate.model_dump(mode="json")) for estimate in estimates
                    ),
                )
            if previous is not None and previous != document:
                raise IdempotencyConflict("Prepared model pins, messages or measurement changed")
            if previous is None:
                operation.external_receipt = document.model_dump(mode="json")
                operation.result_digest = payload_checksum(operation.external_receipt)
            return request

    async def _recover(
        self,
        session: AsyncSession,
        inputs: ModelCallInputs,
        prepared: ModelPreparationFacts,
        messages: bytes,
    ) -> ModelCallRequest | None:
        call = await session.scalar(
            select(ModelCall).where(
                ModelCall.tenant_id == inputs.context.scope.tenant_id,
                ModelCall.operation_id == model_operation_id(inputs),
            )
        )
        if call is None or call.state not in {"sending", "unknown", "received"}:
            return None
        request = _request(call)
        if ModelCallInputs.model_validate(
            request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        ) != inputs or (
            prepared.tenant_id,
            prepared.task_id,
            prepared.operation_id,
            prepared.request_hash,
            prepared.reservation_id,
            prepared.messages_checksum,
        ) != (
            inputs.context.scope.tenant_id,
            inputs.context.owner_id,
            model_operation_id(inputs),
            model_request_hash(inputs),
            request.budget_reservation_id,
            hashlib.sha256(messages).hexdigest(),
        ):
            raise IdempotencyConflict("Recovered model call differs from original preparation")
        reservation = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == prepared.tenant_id,
                ModelBudgetReservation.id == prepared.reservation_id,
            )
        )
        if (
            reservation is None
            or (
                reservation.tenant_id,
                reservation.id,
                reservation.operation_id,
                reservation.request_hash,
                reservation.amount,
            )
            != (
                prepared.tenant_id,
                prepared.reservation_id,
                prepared.operation_id,
                prepared.request_hash,
                prepared.amount_cny,
            )
            or reservation.state not in {"held", "pending", "settled"}
            or reservation.sent_at is None
        ):
            raise InvalidMutation("Recovered model call has no original sent funding fact")
        return request

    async def _messages(
        self,
        session: AsyncSession,
        inputs: ModelCallInputs,
        grant: BudgetGrant,
        *,
        composer: ModelMessageComposer | None = None,
    ) -> bytes:
        c = inputs.context
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
        )
        if (
            release is None
            or release.source_kind != "assembly"
            or release.status != "executable"
            or release.release_version != c.release.version
            or release.checksum != c.release.checksum
            or datetime.now(UTC) >= inputs.deadline
        ):
            raise InvalidMutation("Prepared model release or deadline is invalid")
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        ref = snapshot.content.prompt
        if ref is None:
            raise InvalidMutation("Prepared model requires its fixed prompt")
        subject = AuthorizationSubject(
            grant.context.principal_id,
            grant.context.actor_type,
            grant.context.authentication_method,
            grant.context.tenant_id,
            f"model-prepare:{model_operation_id(inputs)}",
            grant.context.correlation_id,
            grant.context.trace_id,
        )
        parent = await self._policies.get_object(subject, AssetKind.PROMPT, ref.object_id)
        if parent.status != "active":
            raise InvalidMutation("Prepared model prompt is disabled")
        prompt = await self._policies.get_version(
            subject, AssetKind.PROMPT, ref.object_id, ref.version
        )
        autonomy_policy = await load_model_autonomy_policy(self._policies, subject, snapshot)
        sources = []
        approved_case_input: ApprovedModelPayload | None = None
        for reference in inputs.input_references:
            source = await self._artifacts.download(
                subject, reference.artifact_id, reference.artifact_version
            )
            await self._export.verify_export(session, subject, inputs, reference, source)
            if has_explicit_request_profile(source):
                approved = await classify_task_model_input(
                    session, c.scope.tenant_id, c.owner_id, reference, source
                )
                if approved.request_binding is None:
                    raise InvalidMutation("Dataset request has no exact evaluation binding")
                if approved_case_input is not None:
                    raise InvalidMutation("A model chat cannot combine distinct dataset requests")
                approved_case_input = await verify_prior_fault_export(
                    self._export, session, subject, inputs, approved
                )
            sources.append(source)
        revisions = await read_input_revisions(self._revisions, session, subject, inputs)
        if approved_case_input is not None:
            approved_case_input = await attach_evaluation_revision_sources(
                session, inputs, approved_case_input, revisions
            )
        selected_composer = composer if composer is not None else self._composer
        if await load_model_autonomy_policy(self._policies, subject, snapshot) != autonomy_policy:
            raise InvalidMutation("Model autonomy policy changed during preparation")
        if approved_case_input is None:
            return selected_composer.compose(
                inputs,
                snapshot,
                prompt,
                tuple(sources),
                revisions=revisions,
                autonomy_policy=autonomy_policy,
            )
        return selected_composer.compose(
            inputs,
            snapshot,
            prompt,
            tuple(sources),
            revisions=revisions,
            approved_case_input=approved_case_input,
            autonomy_policy=autonomy_policy,
        )


class SqlEstimatedModelCallPreparer:
    """Unregistered, default-disabled estimate preparation in the original funding transaction."""

    def __init__(
        self,
        controlled: SqlModelCallPreparer,
        estimator: ModelMessageInputEstimator,
        *,
        enabled: bool = False,
        composer: ModelMessageComposer | None = None,
    ) -> None:
        self._controlled, self._estimator, self._enabled = controlled, estimator, enabled
        self._composer = composer

    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest:
        if self._enabled is not True:
            raise InvalidMutation("Estimated model funding preparation is disabled")
        return await self._controlled._prepare(
            inputs, estimator=self._estimator, composer=self._composer
        )
