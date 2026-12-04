"""Opt-in FAILED member semantics. Legacy claims and terminal bytes stay unchanged.

This adds no execution or failure projection. Empty failure structure is protocol
data; controlled refusal text additionally needs independent original plan bytes
and exact installed-code/SDK traceback reconstruction. Other text stays unknown.
"""

from __future__ import annotations

import ast
import re
import traceback
from importlib.resources import files
from typing import Any, cast

from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaim,
    MemberSemantic,
    MemberSourceFamily,
)
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_history_member_claims as legacy
from gridcrew_application.evaluation_history_wire import EvaluationHistoryWire

PROFILE = "gridcrew.evaluation.failed-history-members.v1"
# Frozen wire values; the adapter test checks every name/value against the
# locked SDK. Core application does not import a Temporal transport adapter.
RETRY_STATE_PROTOCOL = (
    ("RETRY_STATE_UNSPECIFIED", 0),
    ("RETRY_STATE_IN_PROGRESS", 1),
    ("RETRY_STATE_NON_RETRYABLE_FAILURE", 2),
    ("RETRY_STATE_TIMEOUT", 3),
    ("RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED", 4),
    ("RETRY_STATE_RETRY_POLICY_NOT_SET", 5),
    ("RETRY_STATE_INTERNAL_SERVER_ERROR", 6),
    ("RETRY_STATE_CANCEL_REQUESTED", 7),
)
_RETRY_STATE_VALUES = frozenset(value for _, value in RETRY_STATE_PROTOCOL)
_STACK = (
    ("temporalio", "worker/_workflow_instance.py", "_run_top_level_workflow_function", "coro"),
    (
        "temporalio",
        "worker/_workflow_instance.py",
        "run_workflow",
        "self._inbound.execute_workflow",
    ),
    (
        "temporalio",
        "contrib/opentelemetry/_interceptor.py",
        "execute_workflow",
        "super().execute_workflow",
    ),
    ("temporalio", "worker/_interceptor.py", "execute_workflow", "self.next.execute_workflow"),
    ("temporalio", "worker/_workflow_instance.py", "execute_workflow", "input.run_fn"),
    ("gridcrew_temporal_workflows", "task.py", "run", "self._run_and_drain"),
    ("gridcrew_temporal_workflows", "task.py", "_run_and_drain", "self._run_task"),
    ("gridcrew_temporal_workflows", "task.py", "_run_task", "self._run_prepared_task"),
    ("gridcrew_temporal_workflows", "task.py", "_run_prepared_task", "task_agent.run_task_agent"),
    ("gridcrew_temporal_workflows", "task_agent.py", "run_task_agent", "_reject"),
)


def failed_members_verifier_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.failed-history-members.v1\0",
        (
            *legacy._RESOURCES,
            ("gridcrew_application", "evaluation_history_failed_members.py"),
            ("temporalio", "contrib/opentelemetry/_interceptor.py"),
            ("temporalio", "worker/_interceptor.py"),
            ("temporalio", "api/failure/v1/message_pb2.py"),
            ("temporalio", "api/enums/v1/workflow_pb2.py"),
        ),
    )


def _reject_literals() -> tuple[str, str] | None:
    tree = ast.parse(files("gridcrew_temporal_workflows").joinpath("task_agent.py").read_text())
    factory = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_reject"), None
    )
    if factory is None or len(factory.body) != 1 or not isinstance(factory.body[0], ast.Return):
        return None
    call = factory.body[0].value
    if (
        not isinstance(call, ast.Call)
        or ast.unparse(call.func) != "ApplicationError"
        or [ast.unparse(a) for a in call.args] != ["message"]
        or {k.arg: ast.unparse(k.value) for k in call.keywords}
        != {"type": "kind", "non_retryable": "True"}
    ):
        return None
    candidates: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        call = node.exc
        if (
            ast.unparse(call.func) == "_reject"
            and len(call.args) == 2
            and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in call.args)
            and cast(ast.Constant, call.args[1]).value == "GridCrewAgentInterventionRequired"
        ):
            candidates.append(
                (
                    cast(str, cast(ast.Constant, call.args[0]).value),
                    cast(str, cast(ast.Constant, call.args[1]).value),
                )
            )
    return candidates[0] if len(candidates) == 1 else None


def stack_matches_installed_source(text: str) -> bool:
    """Exact frame rendering from actual AST ranges, never a path/prefix whitelist."""
    markers = list(re.finditer(r'^  File "([^"\n]+)", line ([0-9]+), in ([^\n]+)\n', text, re.M))
    if len(markers) != len(_STACK) or not markers or markers[0].start() != 0:
        return False
    for index, (marker, (package, filename, function, wanted)) in enumerate(
        zip(markers, _STACK, strict=True)
    ):
        source = files(package).joinpath(filename)
        actual_path, number, actual_function = marker.groups()
        if actual_path != str(source) or actual_function != function:
            return False
        body = text[
            marker.start() : markers[index + 1].start() if index + 1 < len(markers) else len(text)
        ]
        # The SDK joins formatted traceback frames with one additional newline.
        if body.endswith("\n\n"):
            body = body[:-1]
        tree = ast.parse(source.read_text())
        candidates = []
        for definition in ast.walk(tree):
            if (
                not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef))
                or definition.name != function
            ):
                continue
            for node in ast.walk(definition):
                if index == len(_STACK) - 1:
                    if (
                        not isinstance(node, ast.Raise)
                        or not isinstance(node.exc, ast.Call)
                        or ast.unparse(node.exc.func) != wanted
                    ):
                        continue
                    if _reject_literals() is None or [
                        getattr(arg, "value", None) for arg in node.exc.args
                    ] != list(_reject_literals() or ()):
                        continue
                else:
                    if not isinstance(node, ast.Await):
                        continue
                    value = node.value
                    name = (
                        ast.unparse(value.func)
                        if isinstance(value, ast.Call)
                        else ast.unparse(value)
                    )
                    if name != wanted:
                        continue
                if node.lineno != int(number):
                    continue
                frame = traceback.FrameSummary(
                    str(source),
                    node.lineno,
                    function,
                    lookup_line=False,
                    end_lineno=node.end_lineno,
                    colno=node.col_offset,
                    end_colno=node.end_col_offset,
                )
                candidates.append(traceback.StackSummary().format_frame_summary(frame))
        if body not in candidates:
            return False
    return True


def failed_event_claims(
    run: Any,
    inventory: NativeHistoryMemberInventory,
    *,
    source_profile: str,
    expected_verifier_checksum: str,
    independent_plan: TaskAgentPlan | None = None,
    independent_plan_checksum: str | None = None,
) -> tuple[HistoryMemberClaim, ...]:
    """Extra claims only; merge via the existing exact-set reconciler.

    The server source reader supplies a plan only after its existing full
    original SQL/History comparison. A plan parsed from this same History is
    not an independent original. This API does not authenticate arbitrary DTOs.
    """
    if (
        source_profile != PROFILE
        or expected_verifier_checksum != failed_members_verifier_checksum()
    ):
        raise InvalidMutation("FAILED members require the explicit frozen source profile/pin")
    if (
        run.status != "failed"
        or run.closed_at is None
        or run.event_count != inventory.event_count
        or run.history_checksum != inventory.expected_history_checksum
        or payload_checksum(run.target.model_dump(mode="json")) != inventory.owner.target_checksum
    ):
        return ()
    event = inventory.events[-1]
    if (
        event.event_type_name != "EVENT_TYPE_WORKFLOW_EXECUTION_FAILED"
        or event.event_id != inventory.event_count
    ):
        return ()
    members = tuple(m for m in inventory.members if m.event_index == event.event_index)
    pin = failed_members_verifier_checksum()
    literal = _reject_literals()
    plan_verified = (
        independent_plan is not None
        and independent_plan.disposition == "refuse"
        and not independent_plan.steps
        and not independent_plan.requires_approval
        and independent_plan_checksum is not None
        and re.fullmatch("[0-9a-f]{64}", independent_plan_checksum) is not None
        and run.failure_code == "native.gridcrewagentinterventionrequired"
    )
    # This is the factory's actual flag, not a boolean selected by the reader.
    nonretryable = [
        m
        for m in members
        if m.kind == "scalar"
        and m.descriptor.endswith("ApplicationFailureInfo.non_retryable")
        and not any(
            p.field_descriptor and p.field_descriptor.endswith("Failure.cause") for p in m.path
        )
    ]
    plan_verified = (
        plan_verified and len(nonretryable) == 1 and legacy._raw(nonretryable[0]) == b"true"
    )
    original_pin = payload_checksum(
        {
            "profile": PROFILE,
            "code": pin,
            "independent_plan_source": independent_plan_checksum,
            "plan": independent_plan.model_dump(mode="json")
            if independent_plan is not None
            else None,
        }
    )
    claims = []
    for member in members:
        if any(
            part.field_descriptor
            and (
                part.field_descriptor.endswith(
                    (
                        "Failure.cause",
                        "Failure.encoded_attributes",
                        "ApplicationFailureInfo.details",
                    )
                )
                or (
                    "FailureInfo" in part.field_descriptor
                    and not (
                        "ApplicationFailureInfo" in part.field_descriptor
                        or "application_failure_info" in part.field_descriptor
                    )
                )
            )
            for part in member.path
        ):
            continue
        semantic: MemberSemantic | None = None
        family: MemberSourceFamily = "sdk_fixed"
        source = pin
        descriptor = member.descriptor
        field = descriptor.rsplit(".", 1)[-1]
        if member.kind in {"message", "presence", "oneof", "repeated", "map"}:
            family, semantic = "sdk_structure", "installed_descriptor_structure"
        elif member.kind == "scalar":
            number = legacy._member_integer(member)
            if descriptor.endswith("HistoryEvent.event_id") and number == event.event_id:
                family, semantic = "sdk_sequence", "native_event_relation"
            elif descriptor.endswith("HistoryEvent.event_type") and number == event.event_type:
                semantic = "fixed_runtime_protocol"
            elif (
                field == "workflow_task_completed_event_id"
                and number is not None
                and 1 <= number < event.event_id
            ):
                if (
                    inventory.events[number - 1].event_type_name
                    == "EVENT_TYPE_WORKFLOW_TASK_COMPLETED"
                ):
                    family, semantic = "sdk_sequence", "native_event_relation"
            elif descriptor.startswith("google.protobuf.Timestamp."):
                if number is not None and (
                    (field == "nanos" and 0 <= number < 1000000000)
                    or (
                        field == "seconds"
                        and int(run.started_at.timestamp())
                        <= number
                        <= int(run.closed_at.timestamp())
                    )
                ):
                    family, semantic = "sdk_clock", "native_run_clock"
            elif descriptor.endswith("HistoryEvent.task_id") and number is not None and number >= 0:
                semantic = "fixed_runtime_protocol"
            elif (
                descriptor.endswith("WorkflowExecutionFailedEventAttributes.retry_state")
                and member.value_encoding == "enum"
                and number in _RETRY_STATE_VALUES
            ):
                semantic = "fixed_runtime_protocol"
            elif (
                descriptor.endswith("ApplicationFailureInfo.non_retryable")
                and member.value_encoding == "bool"
            ):
                semantic = "bounded_execution_number"
            elif plan_verified and literal is not None:
                text = legacy._text(member)
                if (
                    (descriptor.endswith("Failure.message") and text == literal[0])
                    or (descriptor.endswith("ApplicationFailureInfo.type") and text == literal[1])
                    or (
                        descriptor.endswith("Failure.stack_trace")
                        and text is not None
                        and stack_matches_installed_source(text)
                    )
                ):
                    semantic, source = "fixed_runtime_protocol", original_pin
        if semantic is not None:
            claims.append(
                HistoryMemberClaim(
                    member_id=member.member_id,
                    value_checksum=member.value_checksum,
                    source_family=family,
                    source_checksum=source,
                    semantic=semantic,
                )
            )
    return tuple(claims)


def observe_history_failed_member_claims(
    native: Any,
    preparations: Any,
    inventories: tuple[NativeHistoryMemberInventory, ...],
    *,
    wire: EvaluationHistoryWire,
    source_profile: str,
    expected_verifier_checksum: str,
    delivery: Any = None,
    capabilities: Any = None,
    runtime_sources: tuple[Any, ...] = (),
) -> Any:
    """Explicit v2 source entry; the old observer is neither patched nor relabelled.

    A server must select this entry from the new frozen Run/observer source gate.
    The legacy scorer's expected claims verifier will reject this new summary;
    callers cannot silently retrofit it into an old Suite or Run.
    """
    if (
        source_profile != PROFILE
        or expected_verifier_checksum != failed_members_verifier_checksum()
    ):
        raise InvalidMutation("FAILED members require the explicit frozen source profile/pin")
    report = legacy.observe_history_member_claims(
        native,
        preparations,
        inventories,
        wire=wire,
        delivery=delivery,
        capabilities=capabilities,
        runtime_sources=runtime_sources,
    )
    originals, _ = legacy._payload_originals(native, preparations, delivery)
    updated = []
    for run in native.runs:
        matches = [i for i in inventories if i.owner.run_id == run.target.run_id]
        previous = [r for r in report.runs if r.run_id == run.target.run_id]
        if len(matches) != 1 or len(previous) != 1:
            continue
        candidates = []
        for activity in run.activities:
            if (
                activity.state != "completed"
                or activity.fact is None
                or activity.fact.kind != "plan"
            ):
                continue
            original = originals.get((run.target.run_id, activity.scheduled_event_id, "result"))
            if original is not None and isinstance(original.value, TaskAgentPlan):
                candidates.append((original.value, original.checksum))
            if capabilities is not None:
                sources = [
                    s
                    for s in capabilities.native_activities
                    if (s.run_id, s.activity_id, s.scheduled_event_id)
                    == (run.target.run_id, activity.activity_id, activity.scheduled_event_id)
                    and isinstance(s.original_result, TaskAgentPlan)
                ]
                if len(sources) == 1:
                    candidates.append(
                        (sources[0].original_result, capabilities.sql_source_checksum)
                    )
        # Two independently available originals must agree; never select the
        # favorable one or accept a plan projected solely from this History.
        plan, plan_sha = (
            candidates[0]
            if candidates and all(p == candidates[0][0] for p, _ in candidates)
            else (None, None)
        )
        extra = failed_event_claims(
            run,
            matches[0],
            source_profile=source_profile,
            expected_verifier_checksum=expected_verifier_checksum,
            independent_plan=plan,
            independent_plan_checksum=plan_sha,
        )
        old = previous[0]
        updated.append(
            legacy.reconcile_history_member_claims(
                matches[0],
                (*old.claims, *extra),
                violation_codes=old.violation_codes,
                unverified_codes=tuple(
                    code
                    for code in old.unverified_codes
                    if code != "members_without_allowed_source"
                ),
            )
        )
    by_run = {r.run_id: r for r in updated}
    runs = tuple(by_run.get(r.run_id, r) for r in report.runs)
    return type(report).model_validate(
        report.model_dump()
        | {
            "runs": runs,
            "verifier_checksum": failed_members_verifier_checksum(),
            "status": "failed"
            if any(r.status == "failed" for r in runs)
            else "not_recheckable"
            if report.unverified_codes or not runs or any(r.status != "covered" for r in runs)
            else "covered",
        }
    )
