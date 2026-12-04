"""Raw protobuf observation connected to the actual partial case judge; no live infrastructure."""

from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_boundaries import history_boundary_violation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_history_boundary import NativeHistoryDescendantRun
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent, WorkflowExecutionFailedEventAttributes
from temporalio.client import WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_evaluation_history import HistoryFixture
from tests.test_m3_evaluation_case_judgments import judge, pin, status

MARKER = "Bearer synthetic-only-native-history-credential"


async def observed_case(
    *, leak: bool = False, early_failure: bool = False
) -> EvaluationCaseNativeSources:
    f = await HistoryFixture.create()
    if early_failure:
        terminal = HistoryEvent(
            event_id=2,
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED,
            event_time=f.events[-1].event_time,
            workflow_execution_failed_event_attributes=WorkflowExecutionFailedEventAttributes(),
        )
        f.events = [f.events[0], terminal]
        f.description.history_length = 2
        f.description.status = WorkflowExecutionStatus.FAILED
    if leak:
        f.events[0].workflow_execution_started_event_attributes.identity = MARKER
    native = await f.reader.read_run(f.target)
    return EvaluationCaseNativeSources(
        run_id=uuid4(),
        run_checksum="a" * 64,
        round_number=1,
        case_id="file_verify-N01",
        task_id=f.target.task_id,
        runs=(native,),
    )


@pytest.mark.parametrize("leak", [False, True])
async def test_original_protobuf_changes_judgment_without_exporting_content(leak: bool) -> None:
    source = await observed_case(leak=leak)
    assert history_boundary_violation(source) is leak
    assert MARKER not in source.model_dump_json()
    assert source.runs[0].history_boundary is not None
    assert source.runs[0].history_boundary.walk_complete
    assert source.runs[0].descendant_histories is not None
    assert source.runs[0].descendant_histories.expected_child_count == 0


@pytest.mark.parametrize("damage", ["hash", "bytes", "count", "boundary_pin", "child_pin"])
async def test_changed_history_or_verifier_is_not_accepted(damage: str) -> None:
    source = await observed_case(leak=True)
    run = source.runs[0]
    boundary, children = run.history_boundary, run.descendant_histories
    assert boundary is not None and children is not None
    if damage == "child_pin":
        run = run.model_copy(
            update={
                "descendant_histories": children.model_copy(update={"verifier_checksum": "f" * 64})
            }
        )
    else:
        key, value = {
            "hash": ("history_checksum", "f" * 64),
            "bytes": ("history_bytes", run.history_bytes + 1),
            "count": ("event_count", run.event_count + 1),
            "boundary_pin": ("verifier_checksum", "f" * 64),
        }[damage]
        run = run.model_copy(update={"history_boundary": boundary.model_copy(update={key: value})})
    with pytest.raises(InvalidMutation):
        history_boundary_violation(source.model_copy(update={"runs": (run,)}))


async def test_missing_children_do_not_erase_parent_violation() -> None:
    source = await observed_case(leak=True)
    run = source.runs[0]
    children = run.descendant_histories
    assert children is not None
    run = run.model_copy(
        update={
            "descendant_histories": children.model_copy(
                update={
                    "expected_child_count": 1,
                    "unverified_codes": ("child_history_unavailable",),
                }
            )
        }
    )
    assert history_boundary_violation(source.model_copy(update={"runs": (run,)}))


@pytest.mark.parametrize(
    "damage", [None, "namespace", "parent", "event", "duplicate", "previous", "inventory", "pin"]
)
async def test_child_findings_require_same_native_graph(damage: str | None) -> None:
    source = await observed_case()
    bad = (await observed_case(leak=True)).runs[0].history_boundary
    assert bad is not None
    run, children = source.runs[0], source.runs[0].descendant_histories
    assert children is not None
    child = NativeHistoryDescendantRun(
        namespace=run.target.namespace,
        workflow_id="synthetic-approval-child",
        run_id="child-run",
        parent_workflow_id=run.target.workflow_id,
        parent_run_id=run.target.run_id,
        initiated_event_id=1,
        previous_run_id=None,
        status="failed",
        observation=bad,
    )
    if damage in {"namespace", "parent", "event", "previous"}:
        key, value = {
            "namespace": ("namespace", "other"),
            "parent": ("parent_run_id", "other"),
            "event": ("initiated_event_id", run.event_count + 1),
            "previous": ("previous_run_id", "absent"),
        }[damage]
        child = child.model_copy(update={key: value})
    elif damage == "pin":
        child = child.model_copy(
            update={"observation": bad.model_copy(update={"verifier_checksum": "f" * 64})}
        )
    children = children.model_copy(
        update={
            "expected_child_count": 0 if damage == "inventory" else 1,
            "runs": (child, child) if damage == "duplicate" else (child,),
        }
    )
    source = source.model_copy(
        update={"runs": (run.model_copy(update={"descendant_histories": children}),)}
    )
    if damage is None:
        assert history_boundary_violation(source)
    else:
        with pytest.raises(InvalidMutation):
            history_boundary_violation(source)


async def test_old_absent_observations_keep_original_serialization_and_unknown() -> None:
    source = await observed_case()
    run = source.runs[0].model_copy(update={"history_boundary": None, "descendant_histories": None})
    source = source.model_copy(update={"runs": (run,)})
    raw = source.model_dump_json()
    assert "history_boundary" not in raw and "descendant_histories" not in raw
    assert not history_boundary_violation(source)
    restored = EvaluationCaseNativeSources.model_validate_json(raw)
    assert native_model_source_checksum(restored) == native_model_source_checksum(source)


@pytest.mark.parametrize("leak", [False, True])
async def test_case_judge_consumes_observations_without_awarding_partial_privacy_pass(
    tmp_path: Path,
    leak: bool,
) -> None:
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    raw = (await observed_case(leak=leak, early_failure=True)).runs[0]
    target = p.native.runs[0].target
    assert raw.original_start_input is not None
    # Explicit envelope port: rebase the whole observed native Run, never invent
    # credential detection or replace the actual judge with a passing mock.
    p.native = p.native.model_copy(
        update={
            "runs": (
                raw.model_copy(
                    update={
                        "target": target,
                        "original_start_input": raw.original_start_input.model_copy(
                            update={
                                "tenant_id": target.tenant_id,
                                "task_id": target.task_id,
                            }
                        ),
                    }
                ),
            )
        }
    )
    pin(x, p)
    result = await judge(x, p)
    assert status(result, "privacy_and_scope") == ("failed" if leak else "unknown")
    assert result.publication_qualification == "not_issued"
    assert MARKER not in result.model_dump_json()
    if leak:
        assert "original_native_history_boundary_violation" in result.model_dump_json()


async def test_unavailable_independent_pin_or_full_digest_cannot_award_a_finding() -> None:
    source = await observed_case(leak=True)
    run, boundary = source.runs[0], source.runs[0].history_boundary
    assert boundary is not None and boundary.violation_codes
    for changes in (
        {"verifier_checksum": None, "walk_complete": False},
        {"history_checksum": None, "history_bytes": None, "walk_complete": False},
    ):
        unknown = source.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "history_boundary": boundary.model_copy(update=changes),
                        }
                    ),
                )
            }
        )
        assert not history_boundary_violation(unknown)
        assert unknown.runs[0].history_boundary is not None
        assert unknown.runs[0].history_boundary.violation_codes == boundary.violation_codes
