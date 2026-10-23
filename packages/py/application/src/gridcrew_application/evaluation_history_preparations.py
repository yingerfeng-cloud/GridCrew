"""Compare the complete preparation carrier inventory with independent original SQL facts."""

from collections import defaultdict
from typing import Any

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_preparations import (
    CARRIERS,
    HistoryPreparationCarrierCounts,
    HistoryPreparationContentObservation,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativePreparationFact,
    NativeRestoreFact,
    NativeResumeFact,
)
from gridcrew_contracts.evaluation_preparations import (
    EvaluationCasePreparationSources,
    HistoricalTaskPreparation,
)
from gridcrew_contracts.task_agent_checkpoint import TaskAgentRestoreDocument
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_contracts.task_agent_resume import TaskAgentResumeDocument
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_RESOURCES = (
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "evaluation_history_preparations.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "execution.py"),
    ("gridcrew_contracts", "task_agent.py"),
    ("gridcrew_contracts", "task_agent_inputs.py"),
    ("gridcrew_contracts", "task_agent_checkpoint.py"),
    ("gridcrew_contracts", "task_agent_resume.py"),
    ("gridcrew_contracts", "task_agent_preparation_snapshot.py"),
    ("gridcrew_persistence", "task_agent_preparation.py"),
    ("gridcrew_persistence", "task_agent_preparation_facts.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "constants.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
)
_ACTIVITIES = {
    "gridcrew.execution.task.prepare.v1": (
        "initial",
        NativePreparationFact,
        TaskAgentPreparationDocument,
    ),
    "gridcrew.task.agent.resume_input.v1": ("resume", NativeResumeFact, TaskAgentResumeDocument),
    "gridcrew.task.agent.restore.v1": ("restore", NativeRestoreFact, TaskAgentRestoreDocument),
}


def history_preparation_contents_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.history-preparation-contents.verifier.v1\0", _RESOURCES
    )


def observe_history_preparation_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryPreparationContentObservation:
    try:
        native = EvaluationCaseNativeSources.model_validate(native.model_dump())
        sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
        native_sha = native_model_source_checksum(native)
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise InvalidMutation(
            "Preparation history sources are invalid original observations"
        ) from None
    if (
        sources.run_id,
        sources.run_checksum,
        sources.round_number,
        sources.case_id,
        sources.task_id,
        sources.native_source_checksum,
    ) != (
        native.run_id,
        native.run_checksum,
        native.round_number,
        native.case_id,
        native.task_id,
        native_sha,
    ):
        raise InvalidMutation("Preparation history sources belong to another original case")
    counts: dict[str, list[int]] = {name: [0, 0, 0] for name in CARRIERS}
    violations: set[str] = set()
    missing: set[str] = set()
    originals: dict[tuple[str, type[Any]], list[HistoricalTaskPreparation]] = defaultdict(list)
    targets = {run.target.run_id: run.target for run in native.runs}
    try:
        for row in sources.preparations:
            row.validate_target(targets[row.native_run_id])
            originals[row.native_run_id, type(row.document)].append(row)
    except (ValueError, KeyError):
        raise InvalidMutation("Preparation source has a different original native owner") from None
    for rows in originals.values():
        rows.sort(key=lambda row: row.document.bootstrap.inputs.context.input_revision)
        revisions = [row.document.bootstrap.inputs.context.input_revision for row in rows]
        if len(set(revisions)) != len(revisions):
            raise InvalidMutation("Preparation source has ambiguous original operations")
    used: dict[tuple[str, type[Any]], int] = defaultdict(int)
    first = native.runs[0].target
    previous = None
    for run in native.runs:
        target = run.target
        if (
            target.task_id != native.task_id
            or (
                target.tenant_id,
                target.organization_id,
                target.workspace_id,
                target.execution_principal_id,
                target.namespace,
                target.workflow_id,
                target.release_checksum,
            )
            != (
                first.tenant_id,
                first.organization_id,
                first.workspace_id,
                first.execution_principal_id,
                first.namespace,
                first.workflow_id,
                first.release_checksum,
            )
            or (previous is None and target.run_generation != 1)
            or (
                previous is not None
                and (
                    previous.status != "continued_as_new"
                    or previous.next_run_id != target.run_id
                    or target.parent_run_id != previous.target.run_id
                    or target.run_generation != previous.target.run_generation + 1
                )
            )
        ):
            raise InvalidMutation("Preparation observation requires the same complete native chain")
        previous = run
        for activity in run.activities:
            mapping = _ACTIVITIES.get(activity.activity_type)
            if mapping is None:
                if isinstance(
                    activity.fact, (NativePreparationFact, NativeResumeFact, NativeRestoreFact)
                ):
                    raise InvalidMutation(
                        "Preparation native fact has a different activity contract"
                    )
                continue
            name, fact_type, document_type = mapping
            fact = activity.fact
            if fact is not None and not isinstance(fact, fact_type):
                raise InvalidMutation("Preparation native fact has a different activity contract")
            key = (target.run_id, document_type)
            candidates = originals[key]
            index = used[key]
            used[key] += 1
            doc = candidates[index].document if index < len(candidates) else None
            snapshot = doc.native_snapshot if doc is not None else None
            request: Any = getattr(fact, "request", None)
            result: Any = getattr(fact, "result", None)
            original_request: Any = (
                snapshot.request
                if isinstance(doc, TaskAgentPreparationDocument) and snapshot
                else doc.request
                if isinstance(doc, (TaskAgentResumeDocument, TaskAgentRestoreDocument))
                else None
            )
            original_result: Any = (
                doc.bootstrap
                if isinstance(doc, TaskAgentResumeDocument)
                else snapshot.result
                if snapshot is not None
                else None
            )
            for suffix, value, original in (
                ("request", request, original_request),
                ("result", result, original_result),
            ):
                if suffix == "result" and activity.state != "completed":
                    continue
                carrier = name + "_" + suffix
                count = counts[carrier]
                count[0] += 1
                if value is None:
                    missing.add(carrier + "_native_unavailable")
                else:
                    count[1] += 1
                if original is None:
                    missing.add(carrier + "_original_unavailable")
                elif value is not None:
                    if value.model_dump(mode="json") == original.model_dump(mode="json"):
                        count[2] += 1
                    else:
                        violations.add(carrier + "_differs_original")
    if not sum(values[0] for values in counts.values()):
        missing.add("preparation_inventory_empty")
    if any(used[key] < len(rows) for key, rows in originals.items()):
        missing.add("preparation_original_inventory_unmatched")
    return HistoryPreparationContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_sha,
            "preparation_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_preparation_contents_verifier_checksum(),
            "carriers": tuple(
                HistoryPreparationCarrierCounts(
                    carrier=carrier,
                    expected=counts[carrier][0],
                    observed=counts[carrier][1],
                    matched=counts[carrier][2],
                )
                for carrier in CARRIERS
            ),
            "status": "differs_original"
            if violations
            else "not_recheckable"
            if missing
            else "verified",
            "violation_codes": tuple(sorted(violations)),
            "unverified_codes": tuple(sorted(missing)),
        }
    )
