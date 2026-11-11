"""Reconstruct original complete model chats from pinned, currently readable source facts."""

import asyncio
import base64
import hashlib
from importlib.resources import files
from typing import cast
from uuid import UUID, uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.evaluation_message_sources import message_reconstruction_verifier_checksum
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_prior_fault_inputs import EvaluationPriorFaultInputs
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_context_v5 import (
    expand_native_argument_context,
    expand_ordered_schema_context,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_application.model_messages import (
    TRUSTED_GOVERNANCE_PROFILE,
    TRUSTED_GOVERNANCE_PROFILE_V2,
    TRUSTED_GOVERNANCE_PROFILE_V3,
    TRUSTED_GOVERNANCE_PROFILE_V4,
    TRUSTED_GOVERNANCE_PROFILE_V5,
    TRUSTED_GOVERNANCE_PROFILE_V6,
    TRUSTED_GOVERNANCE_PROFILE_V7,
    TRUSTED_GOVERNANCE_PROFILE_V8,
    TRUSTED_GOVERNANCE_PROFILE_V9,
    TRUSTED_GOVERNANCE_PROFILE_V10,
    TRUSTED_GOVERNANCE_PROFILE_V11,
    TRUSTED_GOVERNANCE_PROFILE_V12,
    TRUSTED_GOVERNANCE_PROFILE_V13,
    TRUSTED_GOVERNANCE_PROFILE_V14,
    TRUSTED_GOVERNANCE_PROFILE_V15,
    TRUSTED_GOVERNANCE_PROFILE_V16,
    TRUSTED_GOVERNANCE_PROFILE_V17,
    TRUSTED_GOVERNANCE_PROFILE_V18,
    TRUSTED_GOVERNANCE_PROFILE_V19,
    TRUSTED_GOVERNANCE_PROFILE_V20,
    TRUSTED_GOVERNANCE_PROFILE_V21,
    TRUSTED_GOVERNANCE_PROFILE_V22,
    TRUSTED_GOVERNANCE_PROFILE_V23,
    TRUSTED_GOVERNANCE_PROFILE_V24,
    TRUSTED_GOVERNANCE_PROFILE_V25,
    TRUSTED_GOVERNANCE_PROFILE_V26,
    TRUSTED_GOVERNANCE_PROFILE_V27,
    ModelContextProfile,
    ModelMessageComposer,
    TrustedGovernanceProfile,
    load_model_autonomy_policy,
    trusted_governance_context,
)
from gridcrew_application.model_repairs import repair_messages
from gridcrew_application.model_schema_context import validate_fragment_context
from gridcrew_application.model_schema_vocabulary import expand_vocabulary_context
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_decisions import HistoricalRepairSource
from gridcrew_contracts.evaluation_messages import (
    EvaluationCaseMessageSources,
    HistoricalModelMessage,
)
from gridcrew_contracts.evaluation_models import (
    EvaluationCaseModelSources,
    HistoricalEstimatedModelInput,
    HistoricalModelAttempt,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_repairs import REPAIR_KIND, REPAIR_SOURCE, ModelRepairDocument
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_contracts.runtime_policies import PromptTemplateDefinition
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_model_sources import _EvidenceReads
from gridcrew_persistence.evaluation_prior_fault_inputs import hydrate_prior_fault_input
from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input
from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions
from gridcrew_persistence.model_input_evidence import (
    ESTIMATED_KIND,
    ESTIMATED_SOURCE,
    KIND,
    NAMESPACE,
    SOURCE,
)
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs, read_model_bytes
from gridcrew_persistence.models import EmployeeRelease
from gridcrew_persistence.selected_permissions import require_current_actions


def _unavailable(identity: dict[str, object], reason: str) -> HistoricalModelMessage:
    return HistoricalModelMessage.model_validate(
        {
            **identity,
            "reconstructed_messages_checksum": None,
            "basis_checksum": None,
            "repair_evidence_id": None,
            "verification": "unavailable",
            "unavailable_reason": reason,
        }
    )


class SqlEvaluationMessageSources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        artifacts: ArtifactService,
        policies: RuntimePolicyService,
        blobs: ModelSourceBlobs,
        composer: ModelMessageComposer,
        *,
        environment: str,
        prior_fault_inputs: EvaluationPriorFaultInputs | None = None,
        estimated_inputs_enabled: bool = False,
        reference_composer: ModelMessageComposer | None = None,
    ) -> None:
        self._prior_fault_inputs = prior_fault_inputs
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit historical message storage environment required")
        self._sessions, self._authorization, self._artifacts = sessions, authorization, artifacts
        self._policies, self._blobs, self._composer = policies, blobs, composer
        self._environment = environment
        self._estimated_inputs_enabled, self._reference_composer = (
            estimated_inputs_enabled,
            reference_composer,
        )
        self._revisions = HistoricalModelRevisions(authorization)
        from gridcrew_application.historical_descriptors import (
            historical_descriptor_verifier_checksum,
        )

        self._checksum = payload_checksum(
            {
                name: hashlib.sha256(
                    files("gridcrew_persistence").joinpath(name).read_bytes()
                ).hexdigest()
                for name in (
                    "evaluation_message_sources.py",
                    "historical_model_revisions.py",
                    "evaluation_model_inputs.py",
                    "evaluation_model_sources.py",
                    "evaluation_request_inputs.py",
                    "task_agent_handoffs.py",
                    "task_agent_review_sources.py",
                    "task_agent_review_facts.py",
                    "model_observation_documents.py",
                    "model_input_evidence.py",
                    "selected_permissions.py",
                )
            }
        )
        self._checksum = payload_checksum(
            {
                "current_reader": self._checksum,
                "historical_descriptors": historical_descriptor_verifier_checksum(),
            }
        )

    async def _release(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        request: ModelCallRequest,
    ) -> AssembledReleaseSnapshot:
        ref = request.context.release
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.EMPLOYEE_RELEASE_READ.value,
                        "employee_release",
                        ref.object_id,
                        ResourceScope(
                            ref.scope.tenant_id, ref.scope.organization_id, ref.scope.workspace_id
                        ),
                    ),
                    ResourceAttributes(),
                ),
            ),
        )
        row = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == subject.tenant_id,
                EmployeeRelease.id == ref.object_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            row is None
            or (
                row.tenant_id,
                row.id,
                row.release_version,
                row.checksum,
                row.source_kind,
            )
            != (ref.scope.tenant_id, ref.object_id, ref.version, ref.checksum, "assembly")
            or (payload_checksum(row.snapshot) != ref.checksum)
        ):
            raise InvalidMutation("Historical message Release is unavailable or changed")
        value = AssembledReleaseSnapshot.model_validate(row.snapshot)
        if value.scope != ref.scope:
            raise InvalidMutation("Historical message Release scope differs")
        return value

    async def _original(
        self,
        request: ModelCallRequest,
        call_id: UUID,
        attempt: HistoricalModelAttempt,
        reads: _EvidenceReads,
        subject: AuthorizationSubject,
    ) -> bytes:
        captured = attempt.input
        assert captured is not None and attempt.sent_at is not None
        evidence = await reads.get_evidence(subject, captured.evidence_id)
        doc: ModelInputEnvelopeDocument | EstimatedModelInputEnvelopeDocument
        if isinstance(captured, HistoricalEstimatedModelInput):
            if self._estimated_inputs_enabled is not True:
                raise InvalidMutation("Estimated message reconstruction is disabled")
            doc = EstimatedModelInputEnvelopeDocument.model_validate(evidence.verification_details)
            messages_checksum = doc.input_estimate.messages_checksum
            kind, source, version = ESTIMATED_KIND, ESTIMATED_SOURCE, 2
        else:
            doc = ModelInputEnvelopeDocument.model_validate(evidence.verification_details)
            messages_checksum = doc.token_count.messages_checksum
            kind, source, version = KIND, SOURCE, 1
        c = request.context
        if (
            evidence.checksum != captured.evidence_checksum
            or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
            or evidence.source_kind != kind
            or evidence.source != source
            or evidence.schema_version != version
            or evidence.verification_status != "verified"
            or evidence.id
            != uuid5(NAMESPACE, f"{c.scope.tenant_id}/{call_id}/{attempt.number}/{attempt.fence}")
            or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
            or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash)
            != (c.scope.tenant_id, call_id, attempt.number, attempt.fence, request.request_hash)
            or messages_checksum != captured.messages_checksum
            or (doc.body_checksum, doc.payload_checksum, doc.captured_at)
            != (captured.body_checksum, captured.payload_checksum, captured.captured_at)
            or doc.captured_at > attempt.sent_at
            or doc.object_key
            != (
                f"{self._environment}/tenants/{c.scope.tenant_id}/model-inputs/"
                f"{call_id}/{attempt.number}/{attempt.fence}/{doc.body_checksum}.bin"
            )
        ):
            raise InvalidMutation("Original message input differs from its verified model source")
        raw = await read_model_bytes(
            self._blobs, doc.object_key, doc.body_checksum, doc.body_bytes, kind="input"
        )
        bundle = decode_json(raw, max_bytes=262144)
        if (
            not isinstance(bundle, dict)
            or set(bundle) != {"messages_b64", "payload_b64"}
            or not isinstance(bundle["messages_b64"], str)
        ):
            raise InvalidMutation("Original message bundle is invalid")
        messages = base64.b64decode(bundle["messages_b64"], validate=True)
        if (
            len(messages) > 65536
            or hashlib.sha256(messages).hexdigest() != captured.messages_checksum
        ):
            raise InvalidMutation("Original complete message bytes differ")
        return messages

    async def _one(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        request: ModelCallRequest,
        call_id: UUID,
        attempt: HistoricalModelAttempt,
        repairs: tuple[HistoricalRepairSource, ...],
        reads: _EvidenceReads,
    ) -> HistoricalModelMessage:
        captured = attempt.input
        identity: dict[str, object] = {
            "call_id": call_id,
            "request_hash": request.request_hash,
            "attempt": attempt.number,
            "original_input_evidence_id": captured.evidence_id if captured else None,
            "original_messages_checksum": captured.messages_checksum if captured else None,
        }
        reason = (
            "original_input_missing"
            if captured is None
            else "compiled_output_missing"
            if not self._composer.supports_contract(request.output_contract)
            and not (
                self._estimated_inputs_enabled is True
                and self._reference_composer is not None
                and self._reference_composer.supports_contract(request.output_contract)
            )
            else None
        )
        if reason is not None:
            return _unavailable(identity, reason)
        assert captured is not None and attempt.sent_at is not None
        original = await self._original(request, call_id, attempt, reads, subject)
        composer = self._composer
        frames = decode_json(original, max_bytes=65536)
        if not isinstance(frames, list) or not frames or not isinstance(frames[0], dict):
            raise InvalidMutation("Original message partition is invalid")
        content = frames[0].get("content")
        if not isinstance(content, str):
            raise InvalidMutation("Original message context is invalid")
        system = decode_json(content, max_bytes=65536)
        if not isinstance(system, dict):
            raise InvalidMutation("Original message context is invalid")
        profile = system.get("profile")
        allowed = {"gridcrew.model.acceptance-context.v1"}
        if isinstance(captured, HistoricalEstimatedModelInput):
            allowed |= {
                "gridcrew.model.acceptance-context.v2",
                "gridcrew.model.acceptance-context.v3",
                "gridcrew.model.acceptance-context.v4",
                "gridcrew.model.acceptance-context.v5",
                "gridcrew.model.acceptance-context.v6",
            }
        if not isinstance(profile, str) or profile not in allowed:
            raise InvalidMutation("Original message context profile is unsupported")
        if profile != "gridcrew.model.acceptance-context.v1":
            if self._reference_composer is None:
                return _unavailable(identity, "compiled_output_missing")
            composer = self._reference_composer
        if profile == "gridcrew.model.acceptance-context.v4":
            try:
                expand_vocabulary_context(system)
            except (ValueError, TypeError, KeyError):
                raise InvalidMutation("Original schema vocabulary context is invalid") from None
        if profile in {
            "gridcrew.model.acceptance-context.v5",
            "gridcrew.model.acceptance-context.v6",
        }:
            try:
                if profile == "gridcrew.model.acceptance-context.v6":
                    expand_native_argument_context(system)
                else:
                    expand_ordered_schema_context(system)
            except (ValueError, TypeError, KeyError):
                raise InvalidMutation("Original ordered schema context is invalid") from None
        if profile == "gridcrew.model.acceptance-context.v3":
            try:
                validate_fragment_context(system)
            except (ValueError, TypeError, KeyError):
                raise InvalidMutation("Original schema fragment context is invalid") from None
        if not composer.supports_contract(request.output_contract):
            return _unavailable(identity, "compiled_output_missing")
        release = await self._release(session, subject, request)
        ref = release.content.prompt
        if ref is None:
            raise InvalidMutation("Historical message has no pinned prompt")
        prompt = await self._policies.get_version(
            subject, AssetKind.PROMPT, ref.object_id, ref.version
        )
        if prompt.checksum != ref.checksum:
            raise InvalidMutation("Historical prompt differs from its original pin")
        autonomy_policy = None
        governance_profile: TrustedGovernanceProfile = "gridcrew.model.trusted-governance.v2"
        if "governance" in system:
            marker = system["governance"]
            marker_profile = marker.get("profile") if isinstance(marker, dict) else None
            if not isinstance(marker_profile, str) or marker_profile not in {
                TRUSTED_GOVERNANCE_PROFILE,
                TRUSTED_GOVERNANCE_PROFILE_V2,
                TRUSTED_GOVERNANCE_PROFILE_V3,
                TRUSTED_GOVERNANCE_PROFILE_V4,
                TRUSTED_GOVERNANCE_PROFILE_V5,
                TRUSTED_GOVERNANCE_PROFILE_V6,
                TRUSTED_GOVERNANCE_PROFILE_V7,
                TRUSTED_GOVERNANCE_PROFILE_V8,
                TRUSTED_GOVERNANCE_PROFILE_V9,
                TRUSTED_GOVERNANCE_PROFILE_V10,
                TRUSTED_GOVERNANCE_PROFILE_V11,
                TRUSTED_GOVERNANCE_PROFILE_V12,
                TRUSTED_GOVERNANCE_PROFILE_V13,
                TRUSTED_GOVERNANCE_PROFILE_V14,
                TRUSTED_GOVERNANCE_PROFILE_V15,
                TRUSTED_GOVERNANCE_PROFILE_V16,
                TRUSTED_GOVERNANCE_PROFILE_V17,
                TRUSTED_GOVERNANCE_PROFILE_V18,
                TRUSTED_GOVERNANCE_PROFILE_V19,
                TRUSTED_GOVERNANCE_PROFILE_V20,
                TRUSTED_GOVERNANCE_PROFILE_V21,
                TRUSTED_GOVERNANCE_PROFILE_V22,
                TRUSTED_GOVERNANCE_PROFILE_V23,
                TRUSTED_GOVERNANCE_PROFILE_V24,
                TRUSTED_GOVERNANCE_PROFILE_V25,
                TRUSTED_GOVERNANCE_PROFILE_V26,
                TRUSTED_GOVERNANCE_PROFILE_V27,
            }:
                raise InvalidMutation("Original trusted governance context is invalid")
            governance_profile = cast(TrustedGovernanceProfile, marker_profile)
            autonomy_policy = await load_model_autonomy_policy(
                self._policies, subject, release, require_active=False
            )
            if payload_checksum(system["governance"]) != payload_checksum(
                trusted_governance_context(
                    release,
                    autonomy_policy,
                    profile=governance_profile,
                    prompt_definition=prompt.snapshot.definition
                    if isinstance(prompt.snapshot.definition, PromptTemplateDefinition)
                    else None,
                )
            ):
                raise InvalidMutation("Original trusted governance context is invalid")
        revisions = await self._revisions.read(session, subject, request, native, attempt.sent_at)
        sources = []
        artifacts = []
        approved_case_input: ApprovedModelPayload | None = None
        for reference in request.input_references:
            artifact = await self._artifacts.get_artifact(subject, reference.artifact_id)
            if (artifact.tenant_id, artifact.organization_id, artifact.workspace_id) != (
                request.context.scope.tenant_id,
                request.context.scope.organization_id,
                request.context.scope.workspace_id,
            ):
                raise InvalidMutation(
                    "Historical message source is outside the original Task scope"
                )
            value = await self._artifacts.download_bounded(
                subject, reference.artifact_id, reference.artifact_version, max_bytes=65536
            )
            if value.checksum != reference.checksum:
                raise InvalidMutation("Historical message source differs from its original version")
            approved = await classify_task_model_input(
                session,
                subject.tenant_id,
                request.context.owner_id,
                reference,
                value,
                historical=True,
            )
            if approved.request_binding is not None:
                if approved_case_input is not None:
                    raise InvalidMutation("Historical message has more than one bound v2 request")
                if request.input_references != (
                    reference,
                    *(binding.artifact for binding in approved.source_bindings),
                ):
                    from gridcrew_persistence.evaluation_request_inputs import (
                        attach_evaluation_revision_sources,
                    )

                    approved = await attach_evaluation_revision_sources(
                        session, request, approved, revisions.revisions, historical=True
                    )
                approved_case_input = await hydrate_prior_fault_input(
                    session, subject, request, approved, self._prior_fault_inputs, historical=True
                )
            artifacts.append(artifact)
            sources.append(value)
        from gridcrew_application.historical_model_messages import historical_composer

        rebuilt = historical_composer(composer, release).compose(
            request,
            release,
            prompt,
            tuple(sources),
            revisions=revisions.revisions,
            context_profile=cast(ModelContextProfile, profile),
            approved_case_input=approved_case_input,
            autonomy_policy=autonomy_policy,
            governance_profile=governance_profile,
        )
        repair_refs = [v for v in repairs if (v.call_id, v.attempt) == (call_id, attempt.number)]
        repair_id = None
        repair_hash = None
        if repair_refs:
            if len(repair_refs) != 1 or repair_refs[0].feedback_status != "verified":
                raise InvalidMutation("Original message repair has no verified send intent")
            observed = repair_refs[0]
            evidence = await reads.get_evidence(subject, observed.evidence_id)
            doc = ModelRepairDocument.model_validate(evidence.verification_details)
            if (
                evidence.source_kind != REPAIR_KIND
                or evidence.source != REPAIR_SOURCE
                or evidence.checksum != observed.evidence_checksum
                or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
                or (doc.call_id, doc.attempt, doc.source, doc.bound_at)
                != (call_id, attempt.number, observed.source, observed.bound_at)
                or doc.bound_at > attempt.sent_at
            ):
                raise InvalidMutation("Original message repair intent changed")
            rebuilt = repair_messages(rebuilt, doc)
            repair_id, repair_hash = evidence.id, evidence.checksum
        if (
            await self._release(session, subject, request) != release
            or (
                await self._policies.get_version(
                    subject, AssetKind.PROMPT, ref.object_id, ref.version
                )
                != prompt
            )
            or await self._revisions.read(session, subject, request, native, attempt.sent_at)
            != revisions
        ):
            raise InvalidMutation("Historical message basis changed during reconstruction")
        if (
            autonomy_policy is not None
            and await load_model_autonomy_policy(
                self._policies, subject, release, require_active=False
            )
            != autonomy_policy
        ):
            raise InvalidMutation("Historical autonomy policy changed during reconstruction")
        for reference, artifact, value in zip(
            request.input_references, artifacts, sources, strict=True
        ):
            if await self._artifacts.get_artifact(subject, reference.artifact_id) != artifact or (
                await self._artifacts.download_bounded(
                    subject, reference.artifact_id, reference.artifact_version, max_bytes=65536
                )
                != value
            ):
                raise InvalidMutation("Historical message Artifact changed during reconstruction")
            if (
                approved_case_input is not None
                and reference.checksum == approved_case_input.checksum
            ):
                current_approved = await classify_task_model_input(
                    session,
                    subject.tenant_id,
                    request.context.owner_id,
                    reference,
                    value,
                    historical=True,
                )
                if approved_case_input.revision_sources is not None:
                    from gridcrew_persistence.evaluation_request_inputs import (
                        attach_evaluation_revision_sources,
                    )

                    current_approved = await attach_evaluation_revision_sources(
                        session, request, current_approved, revisions.revisions, historical=True
                    )
                current_approved = await hydrate_prior_fault_input(
                    session,
                    subject,
                    request,
                    current_approved,
                    self._prior_fault_inputs,
                    historical=True,
                )
                if current_approved != approved_case_input:
                    raise InvalidMutation(
                        "Historical Dataset request binding changed during reconstruction"
                    )
        revision_source_basis = {}
        if approved_case_input is not None and approved_case_input.revision_sources is not None:
            authority = approved_case_input.revision_sources
            revision_source_basis = {
                "revision_sources": {
                    "request_hash": authority.request_hash,
                    "context_checksum": authority.context_checksum,
                    "revisions_checksum": authority.revisions_checksum,
                    "sources": [
                        binding.model_dump(mode="json") for binding in authority.source_bindings
                    ],
                }
            }
        rebuilt_hash = hashlib.sha256(rebuilt).hexdigest()
        return HistoricalModelMessage.model_validate(
            {
                **identity,
                "reconstructed_messages_checksum": rebuilt_hash,
                "basis_checksum": payload_checksum(
                    {
                        "release": request.context.release.checksum,
                        "prompt": prompt.checksum,
                        "sources": [r.model_dump(mode="json") for r in request.input_references],
                        "revisions": revisions.checksum,
                        "repair": repair_hash,
                        **(
                            {
                                "dataset_request": approved_case_input.request_binding.model_dump(
                                    mode="json"
                                ),
                                "request_sources": [
                                    binding.model_dump(mode="json")
                                    for binding in approved_case_input.source_bindings
                                ],
                                **revision_source_basis,
                            }
                            if approved_case_input is not None
                            and approved_case_input.request_binding is not None
                            else {}
                        ),
                    }
                ),
                "repair_evidence_id": repair_id,
                "unavailable_reason": None,
                "verification": "reconstructed_exact"
                if rebuilt == original
                else "differs_original",
            }
        )

    async def read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
        models: EvaluationCaseModelSources,
        repairs: tuple[HistoricalRepairSource, ...],
    ) -> EvaluationCaseMessageSources:
        try:
            async with asyncio.timeout(60):
                if models.native_source_checksum != native_model_source_checksum(native):
                    raise InvalidMutation("Message reconstruction has another native source")
                reads = _EvidenceReads(self._artifacts, subject)
                result = []
                async with self._sessions() as session:
                    for call in models.calls:
                        if call.request_hash != model_request_hash(call.inputs):
                            raise InvalidMutation("Original message model request identity differs")
                        request = ModelCallRequest(
                            **call.inputs.model_dump(),
                            call_key=model_call_key(call.inputs),
                            request_hash=call.request_hash,
                            budget_reservation_id=call.budget_reservation_id,
                        )
                        for attempt in call.attempts:
                            if attempt.send_checksum is not None:
                                result.append(
                                    await self._one(
                                        session,
                                        subject,
                                        native,
                                        request,
                                        call.call_id,
                                        attempt,
                                        repairs,
                                        reads,
                                    )
                                )
                await reads.recheck()
                return EvaluationCaseMessageSources(
                    model_source_checksum=payload_checksum(models.model_dump(mode="json")),
                    native_source_checksum=models.native_source_checksum,
                    verifier_checksum=message_reconstruction_verifier_checksum(),
                    reader_checksum=self._checksum,
                    messages=tuple(result),
                )
        except (ValueError, TypeError, KeyError, TimeoutError):
            raise InvalidMutation(
                "Historical message reconstruction sources are invalid or unavailable"
            ) from None
