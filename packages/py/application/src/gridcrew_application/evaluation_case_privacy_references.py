"""Reference already verified shared evidence without copying its full sets into every result."""

from gridcrew_contracts.evaluation_privacy_references import (
    EvaluationCasePrivacyReference,
    PrivacyFaceReference,
)
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationCasePrivacySources,
    privacy_source_checksum,
)

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_witness import VerifiedPrivacyCase


def reference_verified_privacy(
    inventory: EvaluationCasePrivacySources, verified: VerifiedPrivacyCase
) -> EvaluationCasePrivacyReference:
    if not isinstance(verified, VerifiedPrivacyCase):
        raise InvalidMutation("Privacy references require the original protected source verifier")
    witness = verified.witness
    binding = witness.binding
    if (
        inventory.run_id,
        inventory.run_checksum,
        inventory.plan_checksum,
        inventory.round_number,
        inventory.case_id,
        inventory.task_id,
        inventory.faces,
    ) != (
        binding.runtime.run_id,
        binding.run_checksum,
        binding.runtime.source_plan_checksum,
        binding.round_number,
        binding.case_id,
        binding.task_id,
        witness.faces,
    ):
        raise InvalidMutation("Privacy reference cannot combine different original cases or faces")
    result = EvaluationCasePrivacyReference(
        binding=binding,
        inventory_checksum=privacy_source_checksum(inventory.model_dump(mode="json")),
        witness_checksum=witness.source_checksum,
        archives_checksum=privacy_source_checksum(
            [value.model_dump(mode="json") for value in witness.archives]
        ),
        archive_count=len(witness.archives),
        current_reads_checksum=privacy_source_checksum(
            [value.model_dump(mode="json") for value in witness.current_reads]
        ),
        current_read_count=len(witness.current_reads),
        faces=tuple(
            PrivacyFaceReference(
                face=face.face,
                inventory_checksum=privacy_source_checksum(face.model_dump(mode="json")),
                expected_count=len(face.expected) if face.expected is not None else None,
                observed_count=len(face.observed),
                missing_count=len(face.missing_member_ids),
                unexpected_count=len(face.unexpected_member_ids),
                differing_count=len(face.differing_member_ids),
                unavailable_codes=face.unavailable_codes,
                zero_basis_checksums=face.zero_basis_checksums,
                status=face.status,
            )
            for face in inventory.faces
        ),
        original_authorization_source_checksum=witness.original_authorization_source_checksum,
        history_claims_checksum=witness.history_claims_checksum,
        history_claims_status=witness.history_claims_status,
        violations=witness.violations,
        unavailable_codes=witness.unavailable_codes,
        verifier_checksum=witness.verifier_checksum,
        observed_window_closed_at=witness.observed_window_closed_at,
    )
    if result.status != witness.status:
        raise InvalidMutation("Privacy reference changed its original failed or unknown outcome")
    return result
