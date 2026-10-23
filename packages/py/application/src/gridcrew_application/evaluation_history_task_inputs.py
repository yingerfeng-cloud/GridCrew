"""Independent original-dispatch and preparation reconstruction of Workflow inputs."""

from collections import defaultdict
from typing import Any

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_task_inputs import (
    CARRIERS,
    HistoryTaskInputCarrierCounts,
    HistoryTaskInputContentObservation,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeCheckpointFact
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_registrations import RunRegistrationObserver

_CHECKPOINT = "gridcrew.task.agent.checkpoint.v1"
_BASE_FIELDS = {"schema_version", "tenant_id", "task_id", "correlation_id", "trace_id"}
_RESOURCES = (
    ("gridcrew_application", "evaluation_history_task_inputs.py"),
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_run_registrations.py"),
    ("gridcrew_application", "dispatch.py"),
    ("gridcrew_contracts", "evaluation_history_task_inputs.py"),
    ("gridcrew_contracts", "evaluation_run_registrations.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "execution.py"),
    ("gridcrew_contracts", "json_values.py"),
    ("gridcrew_contracts", "task_agent_checkpoint.py"),
    ("gridcrew_contracts", "task_agent_continuation.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_persistence", "evaluation_task_start_sources.py"),
    ("gridcrew_persistence", "task_agent_checkpoints.py"),
    ("gridcrew_persistence", "task_agent_preparation_facts.py"),
    ("gridcrew_dispatcher", "main.py"),
    ("gridcrew_temporal_workflows", "evaluation_history.py"),
    ("gridcrew_temporal_workflows", "task.py"),
    ("gridcrew_temporal_workflows", "constants.py"),
    ("gridcrew_temporal_workflows", "converter.py"),
    ("gridcrew_worker_tool", "task_runs.py"),
)


def history_task_input_contents_verifier_checksum() -> str:
    return _resource_checksum(b"gridcrew.history-task-input-contents.verifier.v1\0", _RESOURCES)


def observe_history_task_input_contents(
    native: EvaluationCaseNativeSources, sources: EvaluationCasePreparationSources
) -> HistoryTaskInputContentObservation:
    # Reuse the complete chain, case, DTO and original row ownership boundary.
    observe_history_preparation_contents(native, sources)
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    sources = EvaluationCasePreparationSources.model_validate(sources.model_dump())
    first = native.runs[0].target
    start = sources.start
    if native.runs[-1].status in {"running", "continued_as_new"}:
        raise InvalidMutation("Task input observation requires the complete closed native chain")
    if start is not None and (
        start.scope.tenant_id,
        start.scope.organization_id,
        start.scope.workspace_id,
        start.request.task_id,
        start.first_run_id,
        start.workflow_id,
        start.workflow_build_id,
        start.release_checksum,
        start.input_digest,
    ) != (
        first.tenant_id,
        first.organization_id,
        first.workspace_id,
        first.task_id,
        first.run_id,
        first.workflow_id,
        first.workflow_build_id,
        first.release_checksum,
        first.input_digest,
    ):
        raise InvalidMutation("Original dispatch belongs to another native Task chain")
    counts = {carrier: [0, 0, 0] for carrier in CARRIERS}
    violations: set[str] = set()
    missing: set[str] = set()

    def compare(
        carrier: Any, value: Any, original: Any, base: TaskWorkflowInput | None = None
    ) -> None:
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
        # Known original base fields still fail if a separate reference is missing.
        if value is not None and base is not None:
            request = value.request if isinstance(value, TaskAgentCheckpointRequest) else value
            if (
                request.model_dump(mode="json", include=_BASE_FIELDS)
                != base.model_dump(mode="json", include=_BASE_FIELDS)
                or request.projection_sequence is not None
            ):
                violations.add(carrier + "_differs_original")

    by_run: dict[str, list[Any]] = defaultdict(list)
    for original in sources.preparations:
        by_run[original.native_run_id].append(original)
    expected = start.request if start is not None else None
    base = expected
    registrations = RunRegistrationObserver()
    for run in native.runs:
        target = run.target
        registrations.observe(run, expected, base)
        compare("workflow_start_input", run.original_start_input, expected, base)
        originals = sorted(
            by_run[target.run_id],
            key=lambda row: row.document.bootstrap.inputs.context.input_revision,
        )
        if len({row.document.bootstrap.inputs.context.input_revision for row in originals}) != len(
            originals
        ):
            raise InvalidMutation("Checkpoint original preparation revisions are ambiguous")
        latest = originals[-1] if originals else None
        ref = None
        checkpoint = None
        if latest is not None:
            bootstrap = latest.document.bootstrap
            c = bootstrap.inputs.context
            if c.input_revision >= 2:
                ref = TaskAgentContinuation(
                    run_generation=target.run_generation + 1,
                    parent_run_id=target.run_id,
                    preparation_operation_id=latest.operation_id,
                    preparation_checksum=latest.receipt_checksum,
                    input_revision=c.input_revision,
                    input_digest=c.input_digest,
                    deadline=bootstrap.inputs.deadline,
                )
                if expected is not None:
                    checkpoint = TaskAgentCheckpointRequest(request=expected, bootstrap=bootstrap)
        completed = 0
        for activity in run.activities:
            fact = activity.fact
            if activity.activity_type != _CHECKPOINT:
                if isinstance(fact, NativeCheckpointFact):
                    raise InvalidMutation(
                        "Checkpoint native fact has a different activity contract"
                    )
                continue
            if fact is not None and not isinstance(fact, NativeCheckpointFact):
                raise InvalidMutation("Checkpoint native fact has a different activity contract")
            compare("checkpoint_request", fact.request if fact else None, checkpoint, base)
            if activity.state == "completed":
                completed += 1
                compare("checkpoint_result", fact.result if fact else None, ref)
        if run.status == "continued_as_new":
            if completed != 1:
                missing.add("native_checkpoint_inventory_unavailable")
            carried = (
                expected.model_copy(
                    update={
                        "projection_sequence": None,
                        "continuation": None,
                        "agent_continuation": ref,
                    }
                )
                if expected is not None and ref is not None
                else None
            )
            compare("continue_as_new_input", run.original_continued_input, carried, base)
            expected = carried
    registration_observation = registrations.result()
    return HistoryTaskInputContentObservation.model_validate(
        {
            "run_id": native.run_id,
            "run_checksum": native.run_checksum,
            "round_number": native.round_number,
            "case_id": native.case_id,
            "task_id": native.task_id,
            "native_source_checksum": native_model_source_checksum(native),
            "preparation_source_checksum": payload_checksum(sources.model_dump(mode="json")),
            "verifier_checksum": history_task_input_contents_verifier_checksum(),
            "carriers": tuple(
                HistoryTaskInputCarrierCounts(
                    carrier=carrier,
                    expected=counts[carrier][0],
                    observed=counts[carrier][1],
                    matched=counts[carrier][2],
                )
                for carrier in CARRIERS
            ),
            "status": "differs_original"
            if violations or registration_observation.status == "differs_original"
            else "not_recheckable"
            if missing or registration_observation.status == "not_recheckable"
            else "verified",
            "violation_codes": tuple(sorted(violations)),
            "unverified_codes": tuple(sorted(missing)),
            "run_registrations": registration_observation,
        }
    )
