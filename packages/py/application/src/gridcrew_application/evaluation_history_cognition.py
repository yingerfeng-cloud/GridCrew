"""Compare full cognition wire/result values with original physical-attempt returns."""

from typing import Any

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_cognition import (
    CARRIERS,
    HistoryCognitionContentObservation,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeCognitionFact
from gridcrew_contracts.evaluation_preparations import (
    EvaluationCasePreparationSources,
    HistoricalTaskCognition,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_ACTIVITY = "gridcrew.agent.cognitive.model_step.v1"
_RESOURCES = (
    ("gridcrew_application", "evaluation_history_cognition.py"),
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_contracts", "evaluation_history_cognition.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "task_agent_cognition.py"),
    ("gridcrew_contracts", "cognition.py"),
    ("gridcrew_contracts", "gateways.py"),
    ("gridcrew_persistence", "task_agent_cognition.py"),
    ("gridcrew_persistence", "model_call_authority.py"),
    ("gridcrew_persistence", "evaluation_cognition.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_worker_agent", "cognition.py"),
    ("gridcrew_worker_agent", "factory.py"),
    ("gridcrew_worker_agent", "activity_boundary.py"),
    ("gridcrew_application", "cognitive_returns.py"),
    ("gridcrew_temporal_workflows", "model_execution.py"),
)


def history_cognition_contents_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.history-cognition-contents.verifier.v1\0", _RESOURCES
    )


def observe_history_cognition_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryCognitionContentObservation:
    observe_history_preparation_contents(native, sources)
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
    if native.runs[-1].status in {"running", "continued_as_new"}:
        raise InvalidMutation("Cognition observation requires the complete closed native chain")
    targets = {run.target.run_id: run.target for run in native.runs}
    originals: dict[tuple[str, str, int], HistoricalTaskCognition] = {}
    try:
        for item in sources.cognitions:
            doc = item.document
            item.validate_target(targets[doc.binding.run_id])
            key = doc.binding.run_id, doc.activity_id, doc.activity_attempt
            if key in originals:
                raise InvalidMutation("Original cognition Activity attempt is ambiguous")
            originals[key] = item
    except (ValueError, KeyError):
        raise InvalidMutation("Cognition original belongs to another native owner") from None
    counts = {name: [0, 0, 0] for name in CARRIERS}
    violations: set[str] = set()
    missing: set[str] = set()
    used: set[tuple[str, str, int]] = set()
    activities: set[tuple[str, str]] = set()
    for run in native.runs:
        for activity in run.activities:
            fact = activity.fact
            if activity.activity_type != _ACTIVITY:
                if isinstance(fact, NativeCognitionFact):
                    raise InvalidMutation("Native cognition fact has another Activity contract")
                continue
            if fact is not None and not isinstance(fact, NativeCognitionFact):
                raise InvalidMutation("Native cognition fact has another Activity contract")
            owner = run.target.run_id, activity.activity_id
            if owner in activities:
                raise InvalidMutation("Native cognition Activity identity is ambiguous")
            activities.add(owner)
            # A committed return can lose its SDK response before an Activity retry.
            # Keep every earlier original and verify its unchanged scheduled request,
            # but compare the native terminal result only to its exact last attempt.
            eligible = {
                key: item
                for key, item in originals.items()
                if key[:2] == owner
                and activity.last_started_attempt is not None
                and key[2] <= activity.last_started_attempt
            }
            used.update(eligible)
            request = fact.request if isinstance(fact, NativeCognitionFact) else None
            request_count = counts["cognition_request"]
            request_count[0] += 1
            if request is None:
                missing.add("cognition_request_native_unavailable")
            else:
                request_count[1] += 1
            if not eligible:
                missing.add("cognition_request_original_unavailable")
            elif request is not None:
                if all(
                    request.model_dump(mode="json") == item.document.request.model_dump(mode="json")
                    for item in eligible.values()
                ):
                    request_count[2] += 1
                else:
                    violations.add("cognition_request_differs_original")
            if activity.state != "completed":
                continue
            count = counts["cognition_result"]
            count[0] += 1
            value: Any = fact.result if isinstance(fact, NativeCognitionFact) else None
            original = (
                originals.get((*owner, activity.last_started_attempt))
                if activity.last_started_attempt is not None
                else None
            )
            if value is None:
                missing.add("cognition_result_native_unavailable")
            else:
                count[1] += 1
            if original is None:
                missing.add("cognition_result_original_unavailable")
            elif value is not None:
                if value.model_dump(mode="json") == original.document.result.model_dump(
                    mode="json"
                ):
                    count[2] += 1
                else:
                    violations.add("cognition_result_differs_original")
    if set(originals) - used:
        missing.add("cognition_original_inventory_unmatched")
    return HistoryCognitionContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_model_source_checksum(native),
            "cognition_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_cognition_contents_verifier_checksum(),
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
