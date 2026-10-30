"""Separate SQL metadata from current-subject re-reading of actual prior fault archives."""

from dataclasses import replace

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInputs,
    prior_fault_model_input,
    requires_prior_fault,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload, classify_model_input
from gridcrew_application.prior_fault_observations import prior_fault_producer_checksum
from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInput,
    PriorFaultModelFacts,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.prior_fault_records import PriorFaultArchiveV1
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_datasets import version_view
from gridcrew_persistence.prior_fault_models import (
    PriorFaultCaseInput,
    PriorFaultIntent,
    PriorFaultReceipt,
)
from gridcrew_persistence.prior_fault_observations import _binding, _intent, _receipt


async def bound_prior_fault_metadata(
    session: AsyncSession,
    snapshot: EvaluationDatasetSnapshot,
    dataset_checksum: str,
    case_id: str,
    goal_input: PayloadReference,
) -> EvaluationPriorFaultInput | None:
    """Metadata only: this result cannot enable a model view or stand in for an archive read."""
    if not requires_prior_fault(snapshot.request_manifest, case_id):
        return None
    tenant, dataset, version = snapshot.tenant_id, snapshot.dataset_id, snapshot.version
    row = await session.get(
        PriorFaultCaseInput, (tenant, dataset, version, case_id), populate_existing=True
    )
    if row is None:
        raise InvalidMutation("Prior fault goal has no exact server case association")
    association = _binding(row)
    receipt_row = await session.get(
        PriorFaultReceipt, association.observation_id, populate_existing=True
    )
    intent_row = await session.get(
        PriorFaultIntent, association.observation_id, populate_existing=True
    )
    if receipt_row is None or intent_row is None:
        raise InvalidMutation("Prior fault goal has no original server observation")
    record, intent = _receipt(receipt_row), _intent(intent_row)
    request, observation = intent.request, record.observation
    if (
        (
            association.tenant_id,
            association.dataset_id,
            association.dataset_version,
            association.dataset_checksum,
            association.case_id,
            association.goal_input,
        )
        != (tenant, dataset, version, dataset_checksum, case_id, goal_input)
        or association.record_checksum != receipt_row.record_checksum
        or receipt_row.tenant_id != tenant
        or intent_row.tenant_id != tenant
        or record.intent != intent
        or intent.producer_checksum != prior_fault_producer_checksum()
        or (
            request.dataset.dataset_id,
            request.dataset.version,
            request.dataset.checksum,
            request.case_id,
        )
        != (dataset, version, dataset_checksum, case_id)
        or request.scope
        != AssetScopeContract(
            tenant_id=tenant,
            organization_id=snapshot.organization_id,
            workspace_id=snapshot.workspace_id,
        )
        or observation.http_status != 503
        or observation.outcome != "http_response"
        or not observation.response_complete
        or not observation.authorization_rechecked
        or observation.fault_response is None
    ):
        raise InvalidMutation("Prior fault metadata differs from its immutable Dataset/case record")
    return EvaluationPriorFaultInput(
        observation_id=association.observation_id,
        record_checksum=association.record_checksum,
        archive=record.archive,
        evidence_id=record.upload_evidence_id,
        facts=PriorFaultModelFacts(
            source="gateway_observed",
            http_status=503,
            attempts=1,
            retries=0,
            operation_key=observation.request.read.operation_key,
            response_sha256=observation.response_sha256,
            response_bytes=observation.response_bytes,
            observed_at=observation.completed_at,
        ),
    )


async def hydrate_prior_fault_input(
    session: AsyncSession,
    subject: AuthorizationSubject,
    request: ModelCallInputs | ModelCallRequest,
    approved: ApprovedModelPayload,
    authority: EvaluationPriorFaultInputs | None,
    *,
    historical: bool = False,
) -> ApprovedModelPayload:
    """Only this current-subject port may replace unverified SQL metadata with archive bytes."""
    binding = approved.request_binding
    if binding is None or not requires_prior_fault(approved.request_manifest, binding.case_id):
        return approved
    if authority is None or approved.prior_fault_metadata is None:
        raise InvalidMutation(
            "Prior fault model input has no independently authorized archive reader"
        )
    tenant = subject.tenant_id
    if tenant != request.context.scope.tenant_id:
        raise InvalidMutation("Prior fault archive reader differs from the actual model subject")
    row = await session.get(
        DatasetVersion,
        (tenant, binding.dataset_id, binding.dataset_version),
        populate_existing=True,
    )
    parent = await session.get(EvaluationDataset, binding.dataset_id, populate_existing=True)
    references = [r for r in request.input_references if r.checksum == approved.checksum]
    if row is None or parent is None or len(references) != 1:
        raise InvalidMutation("Prior fault input has no unique original Dataset/goal")
    dataset = version_view(parent, row)
    if dataset.checksum != binding.dataset_checksum or (
        dataset.snapshot.organization_id,
        dataset.snapshot.workspace_id,
    ) != (request.context.scope.organization_id, request.context.scope.workspace_id):
        raise InvalidMutation("Prior fault archive is outside its actual model Dataset scope")
    prior = await authority.read_case(
        subject, dataset, binding.case_id, references[0], historical=historical
    )
    actual = prior_fault_model_input(prior)
    archive = PriorFaultArchiveV1.model_validate_json(prior.content)
    source = archive.intent.request
    if actual != approved.prior_fault_metadata or (
        source.dataset.dataset_id,
        source.dataset.version,
        source.dataset.checksum,
        source.case_id,
    ) != (binding.dataset_id, binding.dataset_version, binding.dataset_checksum, binding.case_id):
        raise InvalidMutation("Prior fault authorized bytes differ from the original case binding")
    hydrated = replace(approved, prior_fault_input=prior)
    return classify_model_input(
        ArtifactDownload(
            "verified-prior-goal",
            hydrated.media_type,
            hydrated.checksum,
            len(hydrated.content),
            hydrated.content,
        ),
        approved_case_input=hydrated,
    )


async def verify_prior_fault_export(
    export: object,
    session: AsyncSession,
    subject: AuthorizationSubject,
    request: ModelCallInputs | ModelCallRequest,
    approved: ApprovedModelPayload,
) -> ApprovedModelPayload:
    """A V3 prior model view requires the actual export-authority port, including on repairs."""
    if approved.prior_fault_metadata is None:
        return approved
    verifier = getattr(export, "verify_prior_fault_input", None)
    if not callable(verifier):
        raise InvalidMutation("Prior fault send has no actual archive export verifier")
    result = await verifier(session, subject, request, approved)
    if not isinstance(result, ApprovedModelPayload) or result.prior_fault_input is None:
        raise InvalidMutation("Prior fault export verifier did not return its actual archive read")
    return result
