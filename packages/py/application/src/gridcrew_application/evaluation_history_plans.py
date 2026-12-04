"""Compare original complete plan reads, bound by physical Activity identity."""

from typing import Any

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_plans import CARRIERS, HistoryPlanContentObservation
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativePlanFact
from gridcrew_contracts.evaluation_preparations import (
    EvaluationCasePreparationSources,
    HistoricalTaskPlanRead,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_RESOURCES = (
    ("gridcrew_application", "evaluation_history_plans.py"),
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_application", "task_agent_plans.py"),
    ("gridcrew_contracts", "evaluation_history_plans.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "task_agent.py"),
    ("gridcrew_contracts", "task_agent_plan_read.py"),
    ("gridcrew_contracts", "model_execution.py"),
    ("gridcrew_persistence", "task_agent_plans.py"),
    ("gridcrew_persistence", "task_agent_plan_reads.py"),
    ("gridcrew_persistence", "evaluation_plan_reads.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_worker_tool", "task_agent_activities.py"),
)


def history_plan_contents_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.history-plan-contents.verifier.v1\0", _RESOURCES
    )


def observe_history_plan_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryPlanContentObservation:
    observe_history_preparation_contents(native, sources)
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
    if native.runs[-1].status in {"running", "continued_as_new"}:
        raise InvalidMutation("Plan observation requires the complete closed native chain")
    targets = {run.target.run_id: run.target for run in native.runs}
    originals: dict[tuple[str, str], HistoricalTaskPlanRead] = {}
    try:
        for item in sources.plan_reads:
            doc = item.document
            item.validate_target(targets[doc.binding.run_id])
            key = doc.binding.run_id, doc.activity_id
            if key in originals:
                raise InvalidMutation("Original plan Activity identity is ambiguous")
            originals[key] = item
    except (ValueError, KeyError):
        raise InvalidMutation("Plan original belongs to another native owner") from None
    counts = {name: [0, 0, 0] for name in CARRIERS}
    violations: set[str] = set()
    missing: set[str] = set()
    used = set()
    for run in native.runs:
        for activity in run.activities:
            fact = activity.fact
            if activity.activity_type != "gridcrew.task.agent.load_plan.v1":
                if isinstance(fact, NativePlanFact):
                    raise InvalidMutation("Native plan fact has another Activity contract")
                continue
            if fact is not None and not isinstance(fact, NativePlanFact):
                raise InvalidMutation("Native plan fact has another Activity contract")
            original = originals.get((run.target.run_id, activity.activity_id))
            if original is not None:
                used.add(original.operation_id)
            for suffix in ("request", "result"):
                if suffix == "result" and activity.state != "completed":
                    continue
                carrier = "plan_" + suffix
                count = counts[carrier]
                count[0] += 1
                value: Any = getattr(fact, suffix, None)
                if value is None:
                    missing.add(carrier + "_native_unavailable")
                else:
                    count[1] += 1
                if original is None:
                    missing.add(carrier + "_original_unavailable")
                elif value is not None:
                    expected = getattr(original.document, suffix)
                    if value.model_dump(mode="json") == expected.model_dump(mode="json"):
                        count[2] += 1
                    else:
                        violations.add(carrier + "_differs_original")
    if any(item.operation_id not in used for item in sources.plan_reads):
        missing.add("plan_original_inventory_unmatched")
    return HistoryPlanContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_model_source_checksum(native),
            "plan_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_plan_contents_verifier_checksum(),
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
