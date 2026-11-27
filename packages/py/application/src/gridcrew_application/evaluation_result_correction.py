"""The single ADR-016 amendment to an already closed, immutable evaluation."""

from uuid import UUID, uuid5

from gridcrew_contracts.evaluation_results import (
    RESULT_NAMESPACE,
    EvaluationResultCorrection,
    EvaluationResultDocument,
)
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_contracts.model_first_business import FILE_CAPTURE_RETEST
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord

RUN = FILE_CAPTURE_RETEST
RUN_CHECKSUM = "b9532d537f3bbc73eff806e7ce121134f7480adae91c42e4b67fbeb3b1880e8f"
REGISTERED_RULES = "b18720fc48bda4ee720cb76c2f8d8f8ac2c80f88c7b9eec5495c63e3f85e7069"
ORIGINAL_CASE_VERIFIER = "6018ca5af8291e78a99d91b27af2675ad4585a6fbba8bb57df031849d3dbd932"
REQUESTER = UUID("6c9c884b-a46a-5f69-b290-c8a293b48b86")
TENANT = UUID("ad104a6e-62b5-5382-b8d9-68acd5bf958c")
CLOSING = UUID("75ece8dc-7224-5c91-bec0-7a3ed9e42fff")
KEY = f"evaluation-correction-{RUN.hex}"
RESULT = uuid5(RESULT_NAMESPACE, f"{TENANT}/{REQUESTER}/{KEY}")


def correction_for(
    record: EvaluationRunReadRecord, current: FrozenEvaluationRules
) -> EvaluationResultCorrection | None:
    s, r = record.snapshot, record.receipt
    if (s.run_id, r.run_id, r.checksum, r.created_by, s.scope.tenant_id) != (
        RUN,
        RUN,
        RUN_CHECKSUM,
        REQUESTER,
        TENANT,
    ):
        return None
    original = s.rules
    old, new = original.observer_code, current.observer_code
    if (
        old is None
        or new is None
        or old == new
        or not original.privacy_witness_verifier_checksum
        or not current.privacy_witness_verifier_checksum
        or payload_checksum(original.model_dump(mode="json")) != REGISTERED_RULES
        or original.model_copy(
            update={
                "observer_code": new,
                "privacy_witness_verifier_checksum": current.privacy_witness_verifier_checksum,
            }
        )
        != current
        or old.model_dump(exclude={"packages", "checksum"})
        != new.model_dump(exclude={"packages", "checksum"})
    ):
        return None
    return EvaluationResultCorrection(
        authority="ADR-016/V58/2026-11-24",
        original_observer=old.checksum,
        original_privacy_verifier=original.privacy_witness_verifier_checksum,
        original_case_verifier=ORIGINAL_CASE_VERIFIER,
        review_observer=new.checksum,
        review_privacy_verifier=current.privacy_witness_verifier_checksum,
        review_rules_checksum=payload_checksum(current.model_dump(mode="json")),
    )


def rules_match(record: EvaluationRunReadRecord, current: FrozenEvaluationRules) -> bool:
    return record.snapshot.rules == current or correction_for(record, current) is not None


def publication_rules_match(
    record: EvaluationRunReadRecord, current: FrozenEvaluationRules, result_id: UUID
) -> bool:
    return record.snapshot.rules == current or (
        result_id == RESULT and correction_for(record, current) is not None
    )


def matches_original(document: EvaluationResultDocument, original: FrozenEvaluationRules) -> bool:
    proof = document.correction
    return (
        proof is not None
        and (
            document.run_id,
            document.run_checksum,
            document.rules_checksum,
            document.created_by,
            document.scope.tenant_id,
            document.journal_collection_id,
            document.result_id,
        )
        == (RUN, RUN_CHECKSUM, REGISTERED_RULES, REQUESTER, TENANT, CLOSING, RESULT)
        and document.segments is not None
        and original.observer_code is not None
        and (proof.original_observer, proof.original_privacy_verifier, proof.original_case_verifier)
        == (
            original.observer_code.checksum,
            original.privacy_witness_verifier_checksum,
            ORIGINAL_CASE_VERIFIER,
        )
    )


def matches_current(document: EvaluationResultDocument, current: FrozenEvaluationRules) -> bool:
    checksum = payload_checksum(current.model_dump(mode="json"))
    proof = document.correction
    if proof is None:
        return document.rules_checksum == checksum
    return (
        (document.run_id, document.result_id) == (RUN, RESULT)
        and current.observer_code is not None
        and (proof.review_rules_checksum, proof.review_observer, proof.review_privacy_verifier)
        == (checksum, current.observer_code.checksum, current.privacy_witness_verifier_checksum)
    )
