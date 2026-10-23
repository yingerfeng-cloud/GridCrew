"""Compare complete native registration values with the original committed SQL fact."""

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_registrations import (
    CARRIERS,
    HistoryRegistrationContentObservation,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeRecordResultFact
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_RECORD = "gridcrew.task.agent.record_result.v1"
_RESOURCES = (
    ("gridcrew_application", "evaluation_history_registrations.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_contracts", "evaluation_history_boundary.py"),
    ("gridcrew_contracts", "evaluation_history_registrations.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "task_agent_registration.py"),
    ("gridcrew_contracts", "execution.py"),
    ("gridcrew_contracts", "task_agent.py"),
    ("gridcrew_persistence", "task_agent_controls.py"),
    ("gridcrew_persistence", "task_agent_control_facts.py"),
    ("gridcrew_persistence", "task_agent_registration.py"),
    ("gridcrew_persistence", "evaluation_registration_sources.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_persistence", "dispatch.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "task.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_worker_tool", "task_agent_controls.py"),
)


def history_registration_contents_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.history-registration-contents.verifier.v1\0", _RESOURCES
    )


def observe_history_registration_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryRegistrationContentObservation:
    """Equality proves this content surface only; it never grants whole-case privacy."""
    try:
        native = EvaluationCaseNativeSources.model_validate(native.model_dump())
        sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
        native_sha = native_model_source_checksum(native)
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise InvalidMutation(
            "Registration history sources are invalid original observations"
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
        raise InvalidMutation("Registration history sources belong to another original case")
    if native.runs[-1].status in {"running", "continued_as_new"}:
        raise InvalidMutation("Registration observation requires a complete closed native chain")
    original = sources.registration
    if original is not None:
        try:
            target = next(
                r.target for r in native.runs if r.target.run_id == original.document.run_id
            )
            original.validate_target(target)
        except (StopIteration, ValueError):
            raise InvalidMutation("Registration source has another original native owner") from None
    counts: dict[str, list[int]] = {carrier: [0, 0, 0] for carrier in CARRIERS}
    missing: set[str] = set()
    violations: set[str] = set()
    used = False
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
            raise InvalidMutation(
                "Registration observation requires the same complete native chain"
            )
        previous = run
        for activity in run.activities:
            fact = activity.fact
            if activity.activity_type != _RECORD:
                if isinstance(fact, NativeRecordResultFact):
                    raise InvalidMutation(
                        "Registration native fact has a different activity contract"
                    )
                continue
            if fact is not None and not isinstance(fact, NativeRecordResultFact):
                raise InvalidMutation("Registration native fact has a different activity contract")
            if isinstance(fact, NativeRecordResultFact):
                request = fact.request.request
                if (
                    request.tenant_id,
                    request.task_id,
                    request.run_generation,
                    request.parent_run_id,
                ) != (
                    target.tenant_id,
                    target.task_id,
                    target.run_generation,
                    target.parent_run_id,
                ):
                    raise InvalidMutation(
                        "Registration native request belongs to another original Run"
                    )
            doc = (
                original.document
                if original is not None and original.document.run_id == target.run_id
                else None
            )
            if doc is not None:
                used = True
            for carrier, value, expected in (
                (
                    "registration_request",
                    getattr(fact, "request", None),
                    doc.request if doc else None,
                ),
                ("registration_result", getattr(fact, "result", None), doc.result if doc else None),
            ):
                if carrier == "registration_result" and activity.state != "completed":
                    continue
                count = counts[carrier]
                count[0] += 1
                if value is None:
                    missing.add(carrier + "_native_unavailable")
                else:
                    count[1] += 1
                if expected is None:
                    missing.add(carrier + "_original_unavailable")
                elif value is not None:
                    if value.model_dump(mode="json") == expected.model_dump(mode="json"):
                        count[2] += 1
                    else:
                        violations.add(carrier + "_differs_original")
    if not sum(c[0] for c in counts.values()):
        missing.add("registration_inventory_empty")
    if original is not None and not used:
        missing.add("registration_original_inventory_unmatched")
    return HistoryRegistrationContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_sha,
            "registration_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_registration_contents_verifier_checksum(),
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
            else "verified",
            "violation_codes": tuple(sorted(violations)),
            "unverified_codes": tuple(sorted(missing)),
        }
    )
