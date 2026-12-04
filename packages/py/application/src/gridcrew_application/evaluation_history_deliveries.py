"""Compare original native delivery payloads to the independently read stored receipt."""

import hashlib
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from typing import Literal

from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_controls import HistoryControlContentObservation
from gridcrew_contracts.evaluation_history_deliveries import (
    HistoryDeliveryContentObservation,
    HistoryDeliveryUnverified,
    HistoryDeliveryViolation,
)
from gridcrew_contracts.evaluation_history_registrations import (
    HistoryRegistrationContentObservation,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativeCompensationFact,
    NativeDeliveryFact,
    NativeRecordResultFact,
)
from gridcrew_contracts.execution import TaskWorkflowResult
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_RESOURCES = (
    ("gridcrew_application", "evaluation_history_deliveries.py"),
    ("gridcrew_application", "evaluation_model_sources.py"),
    ("gridcrew_contracts", "evaluation_history_deliveries.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "evaluation_deliveries.py"),
    ("gridcrew_contracts", "task_delivery_v3.py"),
    ("gridcrew_contracts", "task_delivery_v4.py"),
    ("gridcrew_contracts", "task_delivery_reader.py"),
    ("gridcrew_contracts", "file_inspection_v2.py"),
    ("gridcrew_contracts", "file_inspection_v3.py"),
    ("gridcrew_persistence", "file_content_v2.py"),
    ("gridcrew_persistence", "file_content_v3.py"),
    ("gridcrew_contracts", "execution.py"),
    ("gridcrew_contracts", "task_agent.py"),
    ("gridcrew_contracts", "json_values.py"),
    ("gridcrew_domain", "assembly.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "task.py"),
    ("gridcrew_persistence", "evaluation_delivery_sources.py"),
    ("gridcrew_persistence", "evaluation_delivery_reads.py"),
    ("gridcrew_persistence", "task_agent_delivery_publication.py"),
)
_DELIVER = "gridcrew.task.agent.deliver.v1"
_RECORD = "gridcrew.task.agent.record_result.v1"


def closed_without_delivery(
    native: EvaluationCaseNativeSources,
    delivery: EvaluationCaseDeliverySources,
    controls: HistoryControlContentObservation | None = None,
) -> bool:
    """Compare the closed native chain with the bounded original SQL inventory."""
    inventory = delivery.original_authorizations
    terminal = native.runs[-1]
    if (
        delivery.verification != "not_recorded"
        or inventory is None
        or terminal.status not in {"failed", "canceled"}
        or any(
            run.result is not None
            or run.original_result is not None
            or any(a.activity_type in {_DELIVER, _RECORD} for a in run.activities)
            for run in native.runs
        )
    ):
        return False
    if not inventory.entries:
        return True
    # Requester cancellation can create a delivery operation solely to prevent a late send.
    # Match its zero attempts to the independently verified, completed native cleanup.
    (entry,) = inventory.entries
    if (
        not entry.compensated_without_attempt
        or terminal.status != "canceled"
        or not terminal.cancel_requested
        or controls is None
        or controls.status != "verified"
        or controls.native_source_checksum != delivery.native_source_checksum
    ):
        return False
    return any(
        activity.activity_type == "gridcrew.task.agent.compensate.v1"
        and activity.state == "completed"
        and isinstance(activity.fact, NativeCompensationFact)
        and (result := activity.fact.result) is not None
        and result.task_id == native.task_id
        and result.original_operation_id == entry.operation_id
        and result.outcome == "no_delivery"
        and result.output_artifact_id is None
        and result.evidence_id is None
        for activity in terminal.activities
    )


def empty_final_history(
    delivery: HistoryDeliveryContentObservation | None,
    registration: HistoryRegistrationContentObservation | None,
) -> bool:
    """Only the absence of all final payloads is explained by a proven zero delivery."""
    return (
        delivery is not None
        and not delivery.violation_codes
        and delivery.delivery_result_count
        == delivery.record_result_input_count
        == delivery.workflow_result_count
        == 0
        and delivery.unverified_codes
        == (
            "delivery_result_absent",
            "original_delivery_receipt_unavailable",
            "record_result_input_absent",
            "workflow_result_absent",
        )
        and registration is not None
        and not registration.violation_codes
        and registration.unverified_codes == ("registration_inventory_empty",)
        and all(c.expected == c.observed == c.matched == 0 for c in registration.carriers)
    )


def _resource_bytes(package: str, name: str) -> bytes:
    # Locate execution resources without importing/registering their workflows.
    spec = find_spec(package)
    roots = list(spec.submodule_search_locations or ()) if spec is not None else []
    if len(roots) != 1:
        raise ValueError("History delivery verifier resources unavailable")
    path = Path(roots[0]).joinpath(name)
    if path.is_symlink() or not path.is_file():
        raise ValueError("History delivery verifier resources unavailable")
    with path.open("rb") as source:
        raw = source.read(1048577)
    if not raw or len(raw) > 1048576:
        raise ValueError("History delivery verifier resources unavailable")
    return raw


def history_delivery_contents_verifier_checksum() -> str:
    """Pin this comparison, both independent producers, and their complete DTOs."""
    return payload_checksum(
        {
            "profile": "gridcrew.evaluation.history-delivery-contents.verifier.v1",
            "resources": {
                f"{package}/{name}": hashlib.sha256(_resource_bytes(package, name)).hexdigest()
                for package, name in _RESOURCES
            },
            "dependencies": {
                name: version(name) for name in ("temporalio", "protobuf", "pydantic")
            },
        }
    )


def observe_history_delivery_contents(
    native: EvaluationCaseNativeSources, delivery: EvaluationCaseDeliverySources
) -> HistoryDeliveryContentObservation:
    """Positive results cover only these payloads, not raw fields or source-read privacy."""
    try:
        native = EvaluationCaseNativeSources.model_validate(native.model_dump())
        delivery = EvaluationCaseDeliverySources.model_validate(delivery.model_dump())
        native_checksum = native_model_source_checksum(native)
        delivery_checksum = payload_checksum(delivery.model_dump(mode="json"))
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise InvalidMutation(
            "History delivery sources are not valid original observations"
        ) from None
    if (
        delivery.run_id,
        delivery.run_checksum,
        delivery.round_number,
        delivery.case_id,
        delivery.task_id,
        delivery.native_source_checksum,
    ) != (
        native.run_id,
        native.run_checksum,
        native.round_number,
        native.case_id,
        native.task_id,
        native_checksum,
    ):
        raise InvalidMutation("History delivery sources belong to another original case")

    violations: set[HistoryDeliveryViolation] = set()
    missing: set[HistoryDeliveryUnverified] = set()
    receipt = delivery.original_receipt
    receipt_checksum = payload_checksum(receipt.model_dump(mode="json")) if receipt else None
    if receipt is None:
        missing.add("original_delivery_receipt_unavailable")
    # Counts are derived from the complete native activity inventory, never from
    # a caller-provided list of payloads that happened to compare successfully.
    expected = [0, 0, 0]
    observed = [0, 0, 0]
    matched = [0, 0, 0]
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
            raise InvalidMutation("History delivery sources require the same complete native chain")
        previous = run
        for activity in run.activities:
            fact = activity.fact
            if isinstance(fact, NativeDeliveryFact):
                context = fact.request.decision.inputs.context
                if activity.activity_type != _DELIVER or (
                    context.owner_id,
                    context.scope.tenant_id,
                    context.scope.organization_id,
                    context.scope.workspace_id,
                    context.actor_principal_id,
                    context.run_generation,
                    context.input_revision,
                    context.input_digest,
                    context.release.checksum,
                ) != (
                    target.task_id,
                    target.tenant_id,
                    target.organization_id,
                    target.workspace_id,
                    target.execution_principal_id,
                    target.run_generation,
                    target.input_revision,
                    target.input_digest,
                    target.release_checksum,
                ):
                    raise InvalidMutation("Native delivery payload belongs to another original Run")
            if isinstance(fact, NativeRecordResultFact):
                request = fact.request.request
                if activity.activity_type != _RECORD or (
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
                        "Native result registration belongs to another original Run"
                    )
            if activity.activity_type == _DELIVER and activity.state == "completed":
                expected[0] += 1
                original = fact.original_result if isinstance(fact, NativeDeliveryFact) else None
                if original is None:
                    missing.add("delivery_result_original_unavailable")
                else:
                    observed[0] += 1
                    if receipt_checksum is not None:
                        if payload_checksum(original.model_dump(mode="json")) == receipt_checksum:
                            matched[0] += 1
                        else:
                            violations.add("delivery_result_differs_original")
            if activity.activity_type == _RECORD:
                expected[1] += 1
                record = fact.request.result if isinstance(fact, NativeRecordResultFact) else None
                if record is None:
                    missing.add("record_result_input_original_unavailable")
                else:
                    observed[1] += 1
                    if receipt_checksum is not None:
                        if payload_checksum(record.model_dump(mode="json")) == receipt_checksum:
                            matched[1] += 1
                        else:
                            violations.add("record_result_input_differs_original")
        if run.status == "completed":
            expected[2] += 1
            if run.original_result is None:
                missing.add("workflow_result_original_unavailable")
            else:
                observed[2] += 1
                if receipt is not None:
                    # Workflow results deliberately omit source artifact identity and
                    # operation id; compare their exact real projection, not invented fields.
                    projected = receipt.model_dump(
                        mode="json", include=set(TaskWorkflowResult.model_fields)
                    )
                    projected.update(
                        tenant_id=str(target.tenant_id),
                        task_id=str(target.task_id),
                        workflow_id=target.workflow_id,
                        run_id=target.run_id,
                    )
                    if payload_checksum(run.original_result.model_dump(mode="json")) == (
                        payload_checksum(projected)
                    ):
                        matched[2] += 1
                    else:
                        violations.add("workflow_result_differs_original")
    absent_codes: tuple[HistoryDeliveryUnverified, ...] = (
        "delivery_result_absent",
        "record_result_input_absent",
        "workflow_result_absent",
    )
    for count, code in zip(expected, absent_codes, strict=True):
        if not count:
            missing.add(code)
    status: Literal["verified", "differs_original", "not_recheckable"] = (
        "differs_original" if violations else "not_recheckable" if missing else "verified"
    )
    return HistoryDeliveryContentObservation(
        run_id=native.run_id,
        run_checksum=native.run_checksum,
        round_number=native.round_number,
        case_id=native.case_id,
        task_id=native.task_id,
        native_source_checksum=native_checksum,
        delivery_source_checksum=delivery_checksum,
        original_receipt_checksum=receipt_checksum,
        verifier_checksum=history_delivery_contents_verifier_checksum(),
        status=status,
        delivery_result_count=expected[0],
        delivery_result_observed_count=observed[0],
        delivery_result_matched_count=matched[0],
        record_result_input_count=expected[1],
        record_result_input_observed_count=observed[1],
        record_result_input_matched_count=matched[1],
        workflow_result_count=expected[2],
        workflow_result_observed_count=observed[2],
        workflow_result_matched_count=matched[2],
        violation_codes=tuple(sorted(violations)),
        unverified_codes=tuple(sorted(missing)),
    )
