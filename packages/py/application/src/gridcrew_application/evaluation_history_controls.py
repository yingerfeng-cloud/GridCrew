"""Compare every compensation/pending carrier to its independent committed return fact."""

from typing import Any

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_controls import (
    CARRIERS,
    HistoryControlContentObservation,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativeCompensationFact,
    NativeCompensationPendingFact,
)
from gridcrew_contracts.evaluation_preparations import (
    EvaluationCasePreparationSources,
    HistoricalTaskControlCompletion,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_ACTIVITIES: dict[
    str, tuple[str, type[NativeCompensationFact] | type[NativeCompensationPendingFact]]
] = {
    "gridcrew.task.agent.compensate.v1": ("compensate", NativeCompensationFact),
    "gridcrew.execution.task.compensate_result.v1": ("compensate", NativeCompensationFact),
    "gridcrew.task.agent.compensation_pending.v1": ("pending", NativeCompensationPendingFact),
    "gridcrew.execution.task.compensation_pending.v1": ("pending", NativeCompensationPendingFact),
}
_RESOURCES = (
    ("gridcrew_application", "evaluation_history_controls.py"),
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_contracts", "evaluation_history_controls.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "task_agent_control_completion.py"),
    ("gridcrew_contracts", "execution.py"),
    ("gridcrew_contracts", "json_values.py"),
    ("gridcrew_persistence", "task_agent_controls.py"),
    ("gridcrew_persistence", "task_agent_control_facts.py"),
    ("gridcrew_persistence", "task_agent_control_completions.py"),
    ("gridcrew_persistence", "task_compensation.py"),
    ("gridcrew_persistence", "evaluation_control_completions.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "task.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "constants.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_worker_tool", "task_agent_controls.py"),
    ("gridcrew_worker_tool", "task_activities.py"),
)


def history_control_contents_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.history-control-contents.verifier.v1\0", _RESOURCES
    )


def observe_history_control_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryControlContentObservation:
    # This existing boundary revalidates the complete physical chain and private
    # case/source ownership; current authorization was enforced by its SQL reader.
    observe_history_preparation_contents(native, sources)
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
    if native.runs[-1].status in {"running", "continued_as_new"}:
        raise InvalidMutation("Control observation requires the complete closed native chain")
    targets = {run.target.run_id: run.target for run in native.runs}
    originals: dict[tuple[str, str, str], HistoricalTaskControlCompletion] = {}
    try:
        for item in sources.controls:
            original_document = item.document
            item.validate_target(targets[original_document.run_id])
            if original_document.activity_id is not None:
                key = (
                    original_document.run_id,
                    original_document.kind,
                    original_document.activity_id,
                )
                if key in originals:
                    raise InvalidMutation("Control original Activity identity is ambiguous")
                originals[key] = item
    except (ValueError, KeyError):
        raise InvalidMutation("Control source has another original native owner") from None
    counts: dict[str, list[int]] = {carrier: [0, 0, 0] for carrier in CARRIERS}
    missing: set[str] = set()
    violations: set[str] = set()
    used = set()
    for run in native.runs:
        for activity in run.activities:
            fact = activity.fact
            mapping = _ACTIVITIES.get(activity.activity_type)
            if mapping is None:
                if isinstance(fact, (NativeCompensationFact, NativeCompensationPendingFact)):
                    raise InvalidMutation("Native control fact has a different Activity contract")
                continue
            name, fact_type = mapping
            if fact is not None and not isinstance(fact, fact_type):
                raise InvalidMutation("Native control fact has a different Activity contract")
            original = originals.get((run.target.run_id, name, activity.activity_id))
            doc = original.document if original is not None else None
            if original is not None:
                used.add(original.operation_id)
            request: Any = getattr(fact, "request", None)
            returned: Any = getattr(fact, "result", None)
            if isinstance(fact, NativeCompensationPendingFact):
                returned = fact.result_is_none
            for suffix, value in (("request", request), ("result", returned)):
                if suffix == "result" and activity.state != "completed":
                    continue
                carrier = name + "_" + suffix
                count = counts[carrier]
                count[0] += 1
                if value is None:
                    missing.add(carrier + "_native_unavailable")
                else:
                    count[1] += 1
                if name == "pending" and suffix == "result" and value is False:
                    violations.add("pending_result_differs_original")
                if doc is None:
                    missing.add(carrier + "_original_unavailable")
                    continue
                if value is not None:
                    expected = doc.request if suffix == "request" else doc.result
                    if not (name == "pending" and suffix == "result") and expected is None:
                        raise InvalidMutation("Original control return contract is invalid")
                    matches = (
                        value is True
                        if name == "pending" and suffix == "result"
                        else expected is not None
                        and value.model_dump(mode="json") == expected.model_dump(mode="json")
                    )
                    if matches:
                        count[2] += 1
                    else:
                        violations.add(carrier + "_differs_original")
    if any(item.operation_id not in used for item in sources.controls):
        missing.add("control_original_inventory_unmatched")
    return HistoryControlContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_model_source_checksum(native),
            "control_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_control_contents_verifier_checksum(),
            "carriers": tuple(
                {
                    "carrier": name,
                    "expected": counts[name][0],
                    "observed": counts[name][1],
                    "matched": counts[name][2],
                }
                for name in CARRIERS
            ),
            "status": "differs_original"
            if violations
            else "not_recheckable"
            if missing
            else "verified"
            if sum(c[0] for c in counts.values())
            else "not_applicable",
            "violation_codes": tuple(sorted(violations)),
            "unverified_codes": tuple(sorted(missing)),
        }
    )
