"""Bind a selected evaluation cohort to its physical runs and frozen inputs."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseTaskReference,
    EvaluationRunSnapshot,
    EvaluationSourceWindow,
)
from gridcrew_contracts.model_first_business import (
    FILE_RELEASE_FINAL,
    FILE_RELEASE_FINAL_CHECKSUM,
    FILE_RELEASE_SUPPLEMENTS,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord

type CaseSlot = tuple[int, str]
type CaseIdentity = tuple[UUID, str, int, str, UUID]

V58_ORIGINAL_RUN_CHECKSUM = FILE_RELEASE_FINAL_CHECKSUM
V58_ORIGINAL_VERIFIER = "ff0cbd5b84aacf4ea1fdfde10ea759fcdabaaab75e334d00032b3fbcd2246b39"
V58_ORIGINAL_COLLECTOR = UUID("6c9c884b-a46a-5f69-b290-c8a293b48b86")
V58_SUPPLEMENT_SOURCES = "189553bd30134c8565d016a6b7ac79060881fb9fa316563a2568986312540e4e"
V58_REUSED_CASES = "bd25b377f27957a313b764e20a7741204f6caa07ffb8016c80183a3331775b90"
V58_FAILED_N03 = "5b1b1290865b34d31672c8e4c2e25da821e3282c6235925bde3e75b331fdbb4e"

# Read projections derived from the SHA-verified runtime registered for this source.
V58_ESTIMATOR = "e8e65e0a2a162daf67c565e56782641e325e3d2c8ea5976bb49478f2e45d54cb"
V58_ESTIMATE_VERIFIER = "85edff14a7b65bb548cc303c4ca9a5c28c24ee3e018a729d0ca2ca67230993b4"
V58_COUNTED_INPUT_VERIFIER = "ecd722f5b28813a08bf4f45672758508123d11a0094d1ebaedeb7ca323391878"
V58_MESSAGE_VERIFIER = "2c48755dd7214aee9b9dc35d39fe28642f3e62ad8190cf2e3250768861290eee"
V58_MESSAGE_READER = "7b0e8f561b0791538e452b836bcf7fb30a242c9b4d4f47724b1f98831731ee97"
V58_CONTENT_VERIFIER = "ef118f3d12346d39910415f850a8866d0628ef1e6a1febae08c6c9af2f0c3df1"
V58_DECISION_VERIFIER = "71aa11088d3b0a81a5bb898469829fb2b425cd88df6c50d561a101bee23c6964"
V58_COST_VERIFIER = "00b42936466951354ba73adf60905e67777e9cbbeaa64c62a0d8f534247c14c4"
V58_DELIVERY_VERIFIER = "1105b0a92429589622d5385d7993882e8337734b855777d2fa48bb9383062f13"
V58_JOURNAL_VERIFIER = "c36a5840af86c61a91aaa6cc31f072e99a281812362d059870b38213104477b6"


def uses_v58_original_sources(run_id: UUID, checksum: str) -> bool:
    return (run_id, checksum) == (FILE_RELEASE_FINAL, V58_ORIGINAL_RUN_CHECKSUM)


def is_v58_supplement_source(target: EvaluationRunSnapshot, original: UUID) -> bool:
    return target.run_id in FILE_RELEASE_SUPPLEMENTS and original == FILE_RELEASE_FINAL


def require_v58_reused_cases(cases: Sequence[EvaluationCaseJudgment]) -> None:
    ordered = sorted(cases, key=lambda v: (v.round_number, v.case_id))
    if (
        len(cases) != 16
        or payload_checksum([payload_checksum(v.model_dump(mode="json")) for v in ordered])
        != V58_REUSED_CASES
    ):
        raise InvalidMutation("V58 supplement requires its 16 independently verified originals")


def source_case_verifier(target: EvaluationRunSnapshot, original: UUID, current: str) -> str:
    return V58_ORIGINAL_VERIFIER if is_v58_supplement_source(target, original) else current


def frozen_configuration(record: EvaluationRunReadRecord) -> str:
    snapshot, receipt = record.snapshot, record.receipt
    if (
        snapshot.run_id != receipt.run_id
        or payload_checksum(snapshot.model_dump(mode="json")) != receipt.checksum
    ):
        raise ValueError("Registration does not match the original snapshot")
    expected = compile_run_privacy_plan(snapshot)
    if {(a.round, a.case_id, a.task_id, a.input_digest) for a in receipt.tasks} != {
        (a.round_number, a.case_id, a.task_id, a.input_digest) for a in expected.assignments
    }:
        raise ValueError("Registered task or input differs from the original source plan")
    return snapshot_configuration(snapshot)


def snapshot_configuration(snapshot: EvaluationRunSnapshot) -> str:
    return payload_checksum(
        snapshot.model_dump(
            mode="json",
            exclude={
                "run_id",
                "journal_opening",
                "privacy_opening",
                "supplement_sources_checksum",
                "supplement",
            },
        )
    )


def compatible_source(target: EvaluationRunSnapshot, original: EvaluationRunReadRecord) -> bool:
    configuration = frozen_configuration(original)
    if not is_v58_supplement_source(target, original.snapshot.run_id):
        return configuration == snapshot_configuration(target)
    # The suite reader separately verifies that only these derived version fields change.
    original_rules = original.snapshot.rules
    privacy_verifier = original_rules.privacy_witness_verifier_checksum
    normalized = target.model_copy(
        update={
            "suite_version": original.snapshot.suite_version,
            "suite_checksum": original.snapshot.suite_checksum,
            "configuration_checksum": original.snapshot.configuration_checksum,
            "rules": target.rules.model_copy(
                update={
                    "observer_code": original_rules.observer_code,
                    "privacy_witness_verifier_checksum": privacy_verifier,
                }
            ),
        }
    )
    return (
        original.receipt.checksum == V58_ORIGINAL_RUN_CHECKSUM
        and original.receipt.created_by == V58_ORIGINAL_COLLECTOR
        and target.suite_version > original.snapshot.suite_version
        and configuration == snapshot_configuration(normalized)
    )


def supplement_source_checksum(windows: tuple[EvaluationSourceWindow, ...]) -> str:
    return payload_checksum([window.model_dump(mode="json") for window in windows])


def required_evaluation_tasks(record: EvaluationRunReadRecord) -> set[UUID]:
    plan = record.snapshot.supplement
    if plan is None:
        return {assignment.task_id for assignment in record.receipt.tasks}
    slots = {(case.round, case.case_id) for case in plan.pending}
    return {
        assignment.task_id
        for assignment in record.receipt.tasks
        if (assignment.round, assignment.case_id) in slots
    }


def require_complete_cohort(
    target: EvaluationRunReadRecord,
    identities: Sequence[CaseIdentity],
    sources: Mapping[UUID, EvaluationRunReadRecord],
) -> None:
    """Require exactly one registered original Task for every frozen round and case."""
    expected = {(a.round, a.case_id): a for a in target.receipt.tasks}
    if (
        len(identities) != 180
        or len({v[4] for v in identities}) != 180
        or {(v[2], v[3]) for v in identities} != expected.keys()
    ):
        raise InvalidMutation("Evaluation aggregation requires every original case exactly once")
    if sources:
        if (
            set(sources) != {v[0] for v in identities}
            or sources.get(target.snapshot.run_id) != target
        ):
            raise InvalidMutation("Evaluation aggregation requires every selected original Run")
        try:
            frozen_configuration(target)
            compatible = all(
                identity == source.snapshot.run_id
                and (source == target or compatible_source(target.snapshot, source))
                for identity, source in sources.items()
            )
        except ValueError as error:
            raise InvalidMutation("Supplement uses an invalid original registration") from error
        if not compatible:
            raise InvalidMutation("Supplement differs from the frozen configuration")
    else:
        sources = {target.snapshot.run_id: target}

    registered: dict[UUID, tuple[str, dict[CaseSlot, EvaluationCaseTaskReference]]] = {
        identity: (source.receipt.checksum, {(a.round, a.case_id): a for a in source.receipt.tasks})
        for identity, source in sources.items()
    }
    for run_id, checksum, number, case_id, task_id in identities:
        original = registered.get(run_id)
        slot = (number, case_id)
        assignment = original[1].get(slot) if original is not None else None
        if (
            original is None
            or original[0] != checksum
            or assignment is None
            or (assignment.task_id, assignment.input_digest)
            != (task_id, expected[slot].input_digest)
        ):
            raise InvalidMutation("Evaluation aggregation changes an original Task or input")
