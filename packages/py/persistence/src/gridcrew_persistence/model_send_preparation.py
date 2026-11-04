"""Private input preparation without provider calls or Task state updates."""

import hashlib
from datetime import UTC, datetime

from gridcrew_application import AuthorizationSubject, InvalidMutation, ResourceNotFound
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.evaluation_dataset_inputs import has_explicit_request_profile
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_application.model_messages import (
    ModelMessageComposer,
    ModelMessageInputEstimator,
    ModelMessageTokenCounter,
    TrustedGovernanceProfile,
    load_model_autonomy_policy,
)
from gridcrew_application.model_repairs import repair_messages
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import (
    ModelInputTokenEstimate,
    PreparedEstimatedModelExchange,
)
from gridcrew_contracts.model_sending import (
    ModelAttemptClaim,
    ModelInputTokenCount,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import AssetKind
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_prior_fault_inputs import verify_prior_fault_export
from gridcrew_persistence.evaluation_request_inputs import (
    attach_evaluation_revision_sources,
    classify_task_model_input,
)
from gridcrew_persistence.model_call_authority import InputExportProof
from gridcrew_persistence.model_call_models import ModelCall, ModelCallAttempt
from gridcrew_persistence.model_calls import (
    ModelCallAuthority,
    ModelRepairProof,
    _grant_matches,
    _request,
    send_claim_matches,
)
from gridcrew_persistence.models import EmployeeRelease
from gridcrew_persistence.task_input_revisions import ModelInputRevisionReader, read_input_revisions


class SqlModelSendPreparer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: ModelCallAuthority,
        artifacts: ArtifactService,
        export: InputExportProof,
        policies: RuntimePolicyService,
        inventory: ModelTargetInventory,
        composer: ModelMessageComposer,
        counter: ModelMessageTokenCounter,
        *,
        revisions: ModelInputRevisionReader | None = None,
    ) -> None:
        self._sessions, self._authority = sessions, authority
        self._artifacts, self._export, self._policies = artifacts, export, policies
        self._inventory, self._composer, self._counter = inventory, composer, counter
        self._repairs: ModelRepairProof | None = None
        self._revisions = revisions

    def configure_repairs(self, repairs: ModelRepairProof) -> None:
        if self._repairs is not None:
            raise ValueError("Repair proof may only be configured once before serving")
        self._repairs = repairs

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedModelExchange:
        target, messages = await self._compose(request, claim)
        # Count locally. Missing exact model/framing assets never receive a guessed default.
        try:
            count = ModelInputTokenCount.model_validate(
                self._counter.count(request, target, messages).model_dump()
            )
        except ValueError:
            raise InvalidMutation(
                "Exact model chat token count is unavailable or invalid"
            ) from None
        if (
            count.target != target
            or count.request_hash != request.request_hash
            or count.messages_checksum != hashlib.sha256(messages).hexdigest()
            or count.input_token_upper_bound > request.max_input_tokens
            or datetime.now(UTC) >= min(request.deadline, claim.lease_until)
        ):
            raise InvalidMutation("Counted input differs from its exact model/messages or cap")
        credential = self._inventory.resolve_credential(
            claim.tenant_id, target.target_key, target.credential_binding_id
        )
        return PreparedModelExchange(request, target, messages, count, credential)

    async def _compose(
        self,
        request: ModelCallRequest,
        claim: ModelAttemptClaim,
        *,
        composer: ModelMessageComposer | None = None,
        estimated: bool = False,
    ) -> tuple[ModelTargetDescriptor, bytes]:
        if (
            claim.tenant_id != request.context.scope.tenant_id
            or self._inventory.tenant_id != claim.tenant_id
            or not self._inventory.calls_enabled
        ):
            raise InvalidMutation("Enabled exact tenant model preparation is required")
        async with self._sessions() as session, session.begin():
            call = await session.scalar(
                select(ModelCall).where(
                    ModelCall.tenant_id == claim.tenant_id, ModelCall.id == claim.call_id
                )
            )
            if call is None:
                raise ResourceNotFound("Model preparation call is unavailable")
            attempt = await session.get(
                ModelCallAttempt, (claim.tenant_id, claim.call_id, claim.number)
            )
            if (
                _request(call) != request
                or attempt is None
                or not send_claim_matches(call, attempt, claim, datetime.now(UTC))
            ):
                raise InvalidMutation("Model preparation claim or original request is stale")
            grant = await self._authority.authorize(session, request, "claim")
            _grant_matches(request, grant)
            policy = grant.model_policy_definition
            if policy is None or policy.uses_observed_usage != estimated:
                raise InvalidMutation("Model sending mode differs from its fixed policy")
            targets = [t for t in grant.verified_targets if t.target_key == attempt.target_key]
            if len(targets) != 1:
                raise InvalidMutation("Preparation requires one actual verified target")
            target = targets[0]
            if target != ModelTargetDescriptor.model_validate(
                self._inventory.descriptor_data(target.target_key)
            ):
                raise InvalidMutation(
                    "Preparation target differs from its loaded credential snapshot"
                )
            subject = AuthorizationSubject(
                grant.context.principal_id,
                grant.context.actor_type,
                grant.context.authentication_method,
                grant.context.tenant_id,
                f"model-send:{call.operation_id}",
                grant.context.correlation_id,
                grant.context.trace_id,
            )
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == claim.tenant_id,
                    EmployeeRelease.id == request.context.release.object_id,
                )
            )
            if (
                release is None
                or release.source_kind != "assembly"
                or release.status != "executable"
                or release.tenant_id != claim.tenant_id
                or release.id != request.context.release.object_id
                or release.release_version != request.context.release.version
                or release.checksum != request.context.release.checksum
            ):
                raise InvalidMutation("Preparation requires its current assembled release")
            try:
                snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
            except ValueError:
                raise InvalidMutation("Model preparation release snapshot is invalid") from None
            ref = snapshot.content.prompt
            if ref is None:
                raise InvalidMutation("Preparation requires a pinned prompt")
            parent = await self._policies.get_object(subject, AssetKind.PROMPT, ref.object_id)
            if parent.status != "active":
                raise InvalidMutation("Pinned prompt is disabled")
            prompt = await self._policies.get_version(
                subject, AssetKind.PROMPT, ref.object_id, ref.version
            )
            autonomy_policy = await load_model_autonomy_policy(self._policies, subject, snapshot)
            sources = []
            approved_case_input: ApprovedModelPayload | None = None
            for reference in request.input_references:
                source = await self._artifacts.download(
                    subject, reference.artifact_id, reference.artifact_version
                )
                await self._export.verify_export(session, subject, request, reference, source)
                if has_explicit_request_profile(source):
                    approved = await classify_task_model_input(
                        session,
                        request.context.scope.tenant_id,
                        request.context.owner_id,
                        reference,
                        source,
                    )
                    if approved.request_binding is None or approved_case_input is not None:
                        raise InvalidMutation("Model send needs exactly one bound Dataset request")
                    approved_case_input = await verify_prior_fault_export(
                        self._export, session, subject, request, approved
                    )
                sources.append(source)
            revisions = await read_input_revisions(self._revisions, session, subject, request)
            if approved_case_input is not None:
                approved_case_input = await attach_evaluation_revision_sources(
                    session, request, approved_case_input, revisions
                )
            selected_composer = composer if composer is not None else self._composer
            if (
                await load_model_autonomy_policy(self._policies, subject, snapshot)
                != autonomy_policy
            ):
                raise InvalidMutation("Model autonomy policy changed during send preparation")
            governance_profile: TrustedGovernanceProfile = (
                "gridcrew.model.trusted-governance.v3"
                if estimated
                else "gridcrew.model.trusted-governance.v2"
            )
            if approved_case_input is None:
                messages = selected_composer.compose(
                    request,
                    snapshot,
                    prompt,
                    tuple(sources),
                    revisions=revisions,
                    autonomy_policy=autonomy_policy,
                    governance_profile=governance_profile,
                )
            else:
                messages = selected_composer.compose(
                    request,
                    snapshot,
                    prompt,
                    tuple(sources),
                    revisions=revisions,
                    approved_case_input=approved_case_input,
                    autonomy_policy=autonomy_policy,
                    governance_profile=governance_profile,
                )
            if self._repairs is not None:
                repair = await self._repairs.read(session, request, grant, claim)
                if repair is not None:
                    messages = repair_messages(messages, repair)
        return target, messages


class SqlEstimatedModelSendPreparer:
    """Unregistered, default-disabled reuse of the same authorized input builder."""

    def __init__(
        self,
        controlled: SqlModelSendPreparer,
        estimator: ModelMessageInputEstimator,
        *,
        enabled: bool = False,
        composer: ModelMessageComposer | None = None,
    ) -> None:
        self._controlled, self._estimator, self._enabled = controlled, estimator, enabled
        self._composer = composer

    async def prepare(
        self, request: ModelCallRequest, claim: ModelAttemptClaim
    ) -> PreparedEstimatedModelExchange:
        if self._enabled is not True:
            raise InvalidMutation("Estimated input preparation is disabled")
        target, messages = await self._controlled._compose(
            request, claim, composer=self._composer, estimated=True
        )
        try:
            estimate = ModelInputTokenEstimate.model_validate(
                self._estimator.estimate(request, target, messages).model_dump()
            )
        except ValueError:
            raise InvalidMutation("Model input estimate is unavailable or invalid") from None
        if (
            estimate.target != target
            or estimate.request_hash != request.request_hash
            or estimate.messages_checksum != hashlib.sha256(messages).hexdigest()
            or estimate.estimated_input_tokens > request.max_input_tokens
            or datetime.now(UTC) >= min(request.deadline, claim.lease_until)
        ):
            raise InvalidMutation("Estimated input differs from its exact model/messages or cap")
        credential = self._controlled._inventory.resolve_credential(
            claim.tenant_id, target.target_key, target.credential_binding_id
        )
        return PreparedEstimatedModelExchange(request, target, messages, estimate, credential)
