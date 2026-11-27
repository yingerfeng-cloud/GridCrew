"""V3-only comparison of independently authorized prior inputs, with raw provenance retained."""

import hashlib
from dataclasses import dataclass, field
from importlib.resources import files
from uuid import UUID

from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_comparisons import EvaluationPriorComparisonCase
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.evaluation_prior_fault_inputs import EvaluationRequestInputV3
from gridcrew_contracts.evaluation_requests import EvaluationRequestManifestV3
from gridcrew_contracts.prior_fault_records import PriorFaultArchiveV1
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInputs,
    VerifiedPriorFaultInput,
    prior_fault_input_verifier_checksum,
    prior_fault_model_input,
    requires_prior_fault,
)
from gridcrew_application.evaluation_request_inputs import compiled_request_manifest
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


@dataclass(frozen=True, slots=True)
class ComparisonPriorCase:
    case_id: str
    goal: PayloadReference
    download: ArtifactDownload = field(repr=False)
    prior: VerifiedPriorFaultInput = field(repr=False)


@dataclass(frozen=True, slots=True)
class CheckedComparisonPriorInputs:
    run_id: UUID
    run_checksum: str
    dataset_checksum: str
    cases: tuple[ComparisonPriorCase, ...] = field(repr=False)


def comparison_input_verifier_checksum() -> str:
    return payload_checksum(
        {
            "consumer": {
                f"{package}/{name}": hashlib.sha256(
                    files(package).joinpath(name).read_bytes()
                ).hexdigest()
                for package, names in (
                    (
                        "gridcrew_application",
                        ("evaluation_comparison_inputs.py", "evaluation_comparisons.py"),
                    ),
                    ("gridcrew_contracts", ("evaluation_comparisons.py",)),
                )
                for name in names
            },
            "prior_input_authority": prior_fault_input_verifier_checksum(),
        }
    )


def needs_prior_comparison(dataset: EvaluationDatasetVersionView) -> bool:
    return isinstance(dataset.snapshot.request_manifest, EvaluationRequestManifestV3)


def checked_comparison_cases(
    run: EvaluationRunReadRecord,
    dataset: EvaluationDatasetVersionView,
    proof: CheckedComparisonPriorInputs | None,
) -> tuple[EvaluationPriorComparisonCase, ...]:
    """Recompute exact raw bytes; supplied report labels/checksums cannot authorize equivalence."""
    r, d = run.snapshot, dataset.snapshot
    if not needs_prior_comparison(dataset):
        if proof is not None:
            raise InvalidMutation(
                "Prior comparison proof cannot reinterpret an older input version"
            )
        return ()
    if (
        not isinstance(proof, CheckedComparisonPriorInputs)
        or d.schema_version != 2
        or proof.run_id != r.run_id
        or proof.run_checksum != payload_checksum(r.model_dump(mode="json"))
        or proof.dataset_checksum != dataset.checksum
        or not isinstance(d.request_manifest, EvaluationRequestManifestV3)
        or not compiled_request_manifest(d.request_manifest)
        or r.dataset.dataset_id != d.dataset_id
        or r.dataset.version != d.version
        or r.dataset.checksum != dataset.checksum
        or (r.scope.tenant_id, r.scope.organization_id, r.scope.workspace_id)
        != (d.tenant_id, d.organization_id, d.workspace_id)
    ):
        raise InvalidMutation("V3 comparison requires independently read exact Run/Dataset inputs")
    required = {
        c.case_id
        for c in evaluation_preset().cases
        if requires_prior_fault(d.request_manifest, c.case_id)
    }
    if len(required) != 3 or len(proof.cases) != 3 or {v.case_id for v in proof.cases} != required:
        raise InvalidMutation("V3 comparison must verify all three original prior cases")
    original = {c.case_id: c for c in r.cases}
    corpus = {c.case_id: c for c in evaluation_preset().cases}
    if len(r.cases) != 60 or original.keys() != corpus.keys():
        raise InvalidMutation("V3 comparison cannot omit or replace original input cases")
    rows = []
    for item in sorted(proof.cases, key=lambda v: v.case_id):
        raw, prior = item.download, item.prior
        if item.goal != original[item.case_id].goal_input:
            raise InvalidMutation("Prior comparison goal differs from its actual Run reference")
        # This revalidates the real response body and the complete single-read source journal.
        prior_fault_model_input(prior)
        archive = PriorFaultArchiveV1.model_validate_json(prior.content)
        request = archive.intent.request
        if (
            request.scope != r.scope
            or request.case_id != item.case_id
            or request.dataset != r.dataset
            or original[item.case_id].sources
        ):
            raise InvalidMutation("Prior comparison archive is outside its original case/scope")
        compiled = case_input_for_dataset(
            d,
            dataset.checksum,
            corpus[item.case_id],
            prior_fault_input=prior,
            runtime_bindings=r.runtime_bindings,
        )
        if (
            raw.content != compiled.content
            or raw.checksum != compiled.checksum
            or raw.checksum != item.goal.checksum
            or hashlib.sha256(raw.content).hexdigest() != item.goal.checksum
            or raw.size_bytes != len(raw.content)
            or raw.media_type != compiled.media_type
        ):
            raise InvalidMutation(
                "Prior comparison goal is not the actual recompiled Artifact bytes"
            )
        body = EvaluationRequestInputV3.model_validate_json(raw.content)
        o = archive.observation
        assert o.fault_response is not None  # qualified original response was checked above.
        fault = o.fault_response.model_dump(mode="json", exclude={"request_key"})
        semantic = {
            "profile": "gridcrew.m3.prior-fault-business-input.v1",
            "request": body.model_dump(mode="json", exclude={"prior_observations"}),
            "dependency": {
                "input": o.request.read.input.model_dump(mode="json"),
                "fault_response": fault,
                "outcome": o.outcome,
                "tool_implementation_digest": o.tool_implementation_digest,
                "connector_implementation_digest": o.connector_implementation_digest,
                "tool_version": o.request.tool.version,
                "connector_version": o.request.read.connector.version,
                "environment_version": o.request.read.environment.version,
                "response_media_type": o.response_media_type,
                "http_status": o.http_status,
                "attempts": o.attempts,
                "retries": o.retries,
                "response_complete": o.response_complete,
                "authorization_rechecked": o.authorization_rechecked,
            },
        }
        assert archive.closing_raw is not None
        rows.append(
            EvaluationPriorComparisonCase(
                case_id=item.case_id,
                goal=item.goal,
                observation_id=prior.observation_id,
                record_checksum=prior.record_checksum,
                archive=prior.artifact,
                evidence_id=prior.evidence_id,
                response_sha256=o.response_sha256,
                response_bytes=o.response_bytes,
                opening_journal_sha256=hashlib.sha256(archive.opening_raw.encode()).hexdigest(),
                closing_journal_sha256=hashlib.sha256(archive.closing_raw.encode()).hexdigest(),
                operation_key=o.request.read.operation_key,
                started_at=o.started_at,
                completed_at=o.completed_at,
                business_data_time=o.fault_response.data_time,
                business_input_checksum=payload_checksum(semantic),
            )
        )
    return tuple(rows)


class ComparisonPriorInputsReader:
    def __init__(
        self, artifacts: ArtifactService | None, prior_inputs: EvaluationPriorFaultInputs | None
    ) -> None:
        self._artifacts, self._prior_inputs = artifacts, prior_inputs

    async def read(
        self,
        subject: AuthorizationSubject,
        run: EvaluationRunReadRecord,
        dataset: EvaluationDatasetVersionView,
    ) -> CheckedComparisonPriorInputs:
        if self._artifacts is None or self._prior_inputs is None:
            raise InvalidMutation("V3 comparison has no current authorized prior input reader")
        cases = []
        for case in run.snapshot.cases:
            if not requires_prior_fault(dataset.snapshot.request_manifest, case.case_id):
                continue
            prior = await self._prior_inputs.read_case(
                subject, dataset, case.case_id, case.goal_input, historical=True
            )
            raw = await self._artifacts.download_bounded(
                subject,
                case.goal_input.artifact_id,
                case.goal_input.artifact_version,
                max_bytes=65536,
            )
            cases.append(ComparisonPriorCase(case.case_id, case.goal_input, raw, prior))
        proof = CheckedComparisonPriorInputs(
            run.snapshot.run_id,
            payload_checksum(run.snapshot.model_dump(mode="json")),
            dataset.checksum,
            tuple(cases),
        )
        checked_comparison_cases(run, dataset, proof)
        return proof
