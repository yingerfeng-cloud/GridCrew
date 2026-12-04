"""Consume exact raw History members through independent originals and fixed semantics.

This reader never imports an execution adapter, rewrites History, or infers
source authority from an otherwise well-shaped native payload. Unknown members
remain an explicit difference against the complete original inventory.
"""

import ast
import base64
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from importlib.metadata import version
from importlib.resources import files
from typing import Any, Literal, cast
from uuid import UUID

from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_boundary import _resource_checksum
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaim,
    HistoryMemberClaimsObservation,
    HistoryRunMemberClaims,
    HistoryRuntimeMemberSources,
    MemberSemantic,
    MemberSourceFamily,
    MemberUnverified,
    MemberViolation,
)
from gridcrew_contracts.evaluation_history_members import (
    NativeHistoryMember,
    NativeHistoryMemberInventory,
    history_members_verifier_checksum,
    member_canonical_bytes,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.task_agent import READ_EXECUTION_PROFILE, TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_commands import OpenInputRequestInput
from gridcrew_contracts.task_delivery_v3 import TASK_DELIVERY_V3_SOURCE
from gridcrew_contracts.task_delivery_v4 import TASK_DELIVERY_V4_SOURCE
from gridcrew_contracts.task_delivery_v5 import TASK_DELIVERY_V5_SOURCE
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_cognition import observe_history_cognition_contents
from gridcrew_application.evaluation_history_controls import observe_history_control_contents
from gridcrew_application.evaluation_history_deliveries import observe_history_delivery_contents
from gridcrew_application.evaluation_history_plans import observe_history_plan_contents
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_history_registrations import (
    observe_history_registration_contents,
)
from gridcrew_application.evaluation_history_steps import (
    StepPath,
    checked_human_plan_paths,
    verified_step_names,
)
from gridcrew_application.evaluation_history_task_inputs import observe_history_task_input_contents
from gridcrew_application.evaluation_history_task_starts import matched_task_start
from gridcrew_application.evaluation_history_wire import EvaluationHistoryWire
from gridcrew_application.evaluation_history_withdrawals import (
    CANCEL_ACTIVITY,
    WithdrawalEvent,
    withdrawal_events,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum

_RESOURCES = (
    ("gridcrew_application", "evaluation_history_member_claims.py"),
    ("gridcrew_application", "evaluation_history_wire.py"),
    ("gridcrew_temporal_workflows", "evaluation_history_wire.py"),
    ("gridcrew_application", "evaluation_history_withdrawals.py"),
    ("gridcrew_persistence", "evaluation_task_withdrawals.py"),
    ("gridcrew_persistence", "evaluation_preparation_sources.py"),
    ("gridcrew_contracts", "task_agent_input_opening.py"),
    ("gridcrew_contracts", "task_agent_approval.py"),
    ("gridcrew_persistence", "task_lifecycle.py"),
    ("gridcrew_persistence", "task_lifecycle_payloads.py"),
    ("gridcrew_contracts", "task_commands.py"),
    ("gridcrew_application", "evaluation_history_pollers.py"),
    ("gridcrew_application", "evaluation_history_task_starts.py"),
    ("gridcrew_observability", "privacy_task_starts.py"),
    ("gridcrew_worker_agent", "evaluation_workflow_poll.py"),
    ("scripts", "m3_pending_task_starts.py"),
    ("gridcrew_application", "evaluation_history_steps.py"),
    ("gridcrew_application", "position_blueprints.py"),
    ("gridcrew_contracts", "task_publication_previews.py"),
    ("gridcrew_contracts", "platform_skills.py"),
    ("gridcrew_contracts", "file_inspection_v2.py"),
    ("gridcrew_contracts", "file_inspection_v3.py"),
    ("gridcrew_contracts", "document_facts.py"),
    ("gridcrew_contracts", "delivery_review.py"),
    ("gridcrew_application", "platform_skills.py"),
    ("gridcrew_application", "document_facts.py"),
    ("gridcrew_application", "delivery_review.py"),
    ("gridcrew_observability", "privacy_infrastructure_replay.py"),
    ("gridcrew_api", "evaluation_start_admission.py"),
    ("gridcrew_temporal_workflows", "worker_profiles.py"),
    ("gridcrew_temporal_workflows", "worker_health.py"),
    ("gridcrew_contracts", "evaluation_history_member_claims.py"),
    ("gridcrew_contracts", "evaluation_history_members.py"),
    ("gridcrew_contracts", "evaluation_preparations.py"),
    ("gridcrew_contracts", "evaluation_native.py"),
    ("gridcrew_contracts", "task_agent.py"),
    ("gridcrew_contracts", "task_delivery_v3.py"),
    ("gridcrew_contracts", "task_delivery_v4.py"),
    ("gridcrew_contracts", "task_delivery_v5.py"),
    ("gridcrew_application", "evaluation_history_preparations.py"),
    ("gridcrew_application", "evaluation_history_controls.py"),
    ("gridcrew_application", "evaluation_history_plans.py"),
    ("gridcrew_application", "evaluation_history_cognition.py"),
    ("gridcrew_application", "evaluation_history_registrations.py"),
    ("gridcrew_application", "evaluation_history_task_inputs.py"),
    ("gridcrew_application", "evaluation_history_deliveries.py"),
    ("gridcrew_temporal_workflows", "evaluation_history_members.py"),
    ("gridcrew_temporal_workflows", "task.py"),
    ("gridcrew_temporal_workflows", "task_agent.py"),
    ("gridcrew_temporal_workflows", "task_agent_reads.py"),
    ("gridcrew_temporal_workflows", "approval.py"),
    ("gridcrew_temporal_workflows", "activity_policy.py"),
    ("gridcrew_temporal_workflows", "constants.py"),
    ("gridcrew_temporal_workflows", "model_execution.py"),
    ("temporalio", "worker/_workflow_instance.py"),
    ("gridcrew_dispatcher", "main.py"),
)
_EVENTS = frozenset(
    {
        "WORKFLOW_EXECUTION_STARTED",
        "WORKFLOW_EXECUTION_COMPLETED",
        "WORKFLOW_TASK_SCHEDULED",
        "WORKFLOW_TASK_STARTED",
        "WORKFLOW_TASK_COMPLETED",
        "ACTIVITY_TASK_SCHEDULED",
        "ACTIVITY_TASK_STARTED",
        "ACTIVITY_TASK_COMPLETED",
        "MARKER_RECORDED",
        "TIMER_STARTED",
        "TIMER_FIRED",
        "TIMER_CANCELED",
        "UPSERT_WORKFLOW_SEARCH_ATTRIBUTES",
    }
)
_PRIVATE_KEYS = frozenset(
    {
        "api_key",
        "access_token",
        "refresh_token",
        "password",
        "client_secret",
        "authorization",
        "cookie",
        "raw_response",
        "messages",
        "arguments_json",
        "args",
        "goal_summary",
        "rationale",
        "prompt",
        "task_token",
    }
)
_REASONS = frozenset(
    {
        "agent.decision.checked_candidate",
        "model.reconciliation_required",
        "model.call_busy",
        "model.claim_changed",
        "model.candidate_validation_required",
        "model.semantic_validation_required",
        "compensation_activity_failed",
    }
)
_UUID_FIELDS = frozenset(
    {
        "tenant_id",
        "organization_id",
        "workspace_id",
        "task_id",
        "owner_id",
        "object_id",
        "actor_principal_id",
        "correlation_id",
        "artifact_id",
        "evidence_id",
        "call_id",
        "receipt_id",
        "budget_reservation_id",
        "operation_id",
        "preparation_operation_id",
        "requester_principal_id",
        "approver_principal_id",
        "escalation_principal_id",
        "source_artifact_id",
        "output_artifact_id",
        "original_operation_id",
        "compensation_operation_id",
        "execution_id",
        "command_id",
        "assignee_principal_id",
        "approval_id",
    }
)
_FIXED_VALUES = frozenset(
    {
        "task",
        "formal",
        "evaluation",
        "sandbox",
        "understand",
        "route",
        "plan",
        "explain",
        "repair",
        "employee_release",
        "model_policy",
        "skill",
        "tool",
        "connector",
        "workflow",
        "position",
        "candidate",
        "failed",
        "unknown",
        "busy",
        "checked_candidate",
        "invalid",
        "low",
        "medium",
        "high",
        "critical",
        "execute",
        "request_input",
        "request_approval",
        "handoff",
        "refuse",
        "abandoned",
        "no_delivery",
        "manual_handled",
        "gridcrew.agent.acceptance-decision.v1",
        "gridcrew.agent.acceptance-decision.v2",
        "gridcrew.agent.acceptance-decision.v3",
        "gridcrew.task.agent.delivery.v1",
        "gridcrew.task.agent.delivery.v2",
    }
)
_PUBLIC_SUMMARY_KEYS = frozenset({"profile", "step_count", "tool_operations", "manifest_checksum"})
_NUMBER_FIELDS = frozenset(
    {
        "schema_version",
        "version",
        "artifact_version",
        "output_artifact_version",
        "source_artifact_version",
        "input_revision",
        "run_generation",
        "projection_sequence",
        "cancel_event_id",
        "input_round",
        "round",
        "input_count",
        "max_steps",
        "max_tool_operations",
        "max_automatic_seconds",
        "max_input_tokens",
        "max_output_tokens",
        "step_count",
        "tool_operations",
        "byte_count",
        "sequence",
        "input_revision_number",
    }
)
_BOOL_FIELDS = frozenset(
    {"requires_approval", "require_approval", "approval_required", "review_context_required"}
)
_CONTROL_QUEUE = "gridcrew.execution.control.v1"
_WORKFLOW_QUEUE = "gridcrew.execution.workflow.v1"
_STANDARD_RETRY_ERRORS = (
    "GridCrewAuthorizationDenied",
    "GridCrewChecksumMismatch",
    "GridCrewInvalidTaskFact",
    "GridCrewUnsupportedMediaType",
)
_STANDARD_RETRY_ACTIVITIES = {
    "gridcrew.execution.task.prepare.v1",
    "gridcrew.task.agent.load_plan.v1",
    "gridcrew.task.agent.execute_step.v1",
    "gridcrew.task.agent.deliver.v1",
    "gridcrew.task.agent.record_result.v1",
    "gridcrew.task.agent.open_input.v1",
    "gridcrew.task.agent.prepare_approval.v1",
    CANCEL_ACTIVITY,
}
_ACTIVITY_QUEUES = {
    "gridcrew.task.agent.publication_preview.v1": {"gridcrew.execution.tool.v1"},
    "gridcrew.task.agent.open_input.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.prepare_approval.v1": {_CONTROL_QUEUE},
    CANCEL_ACTIVITY: {_CONTROL_QUEUE},
    "gridcrew.execution.task.prepare.v1": {_CONTROL_QUEUE},
    "gridcrew.execution.task.record_result.v1": {_CONTROL_QUEUE},
    "gridcrew.execution.task.register_continued_run.v1": {_CONTROL_QUEUE},
    "gridcrew.execution.task.compensate_result.v1": {_CONTROL_QUEUE},
    "gridcrew.execution.task.compensation_pending.v1": {_CONTROL_QUEUE},
    "gridcrew.agent.cognitive.model_step.v1": {"gridcrew.execution.cognition.v1"},
    "gridcrew.task.agent.load_plan.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.record_result.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.compensate.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.compensation_pending.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.execute_step.v1": {_CONTROL_QUEUE, "gridcrew.execution.tool.v1"},
    "gridcrew.task.agent.deliver.v1": {_CONTROL_QUEUE, "gridcrew.execution.artifact.v1"},
    "gridcrew.task.agent.restore.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.resume_input.v1": {_CONTROL_QUEUE},
    "gridcrew.task.agent.checkpoint.v1": {_CONTROL_QUEUE},
}


def history_member_claims_verifier_checksum() -> str:
    return _resource_checksum(b"gridcrew.evaluation.history-member-claims.v1\0", _RESOURCES)


def _raw(member: NativeHistoryMember) -> bytes:
    if member.value_base64 is None:
        raise ValueError("History member original bytes unavailable")
    return base64.b64decode(member.value_base64, validate=True)


def _text(member: NativeHistoryMember) -> str | None:
    try:
        return _raw(member).decode("utf-8")
    except (ValueError, UnicodeError):
        return None


def _path(member: NativeHistoryMember) -> tuple[tuple[str, int, int | None, str | None], ...]:
    return tuple(
        (part.kind, part.field_number, part.ordinal, part.key_checksum) for part in member.path
    )


def _key(value: str) -> str:
    return hashlib.sha256(b"utf8\0" + value.encode()).hexdigest()


def _semantic(value: Any, keys: tuple[str | int, ...]) -> MemberSemantic | None:
    """Allow explicit reference/numeric/literal fields; never arbitrary LogicalKey text."""
    names = [key for key in keys if isinstance(key, str)]
    name = names[-1] if names else ""
    if any(key in _PRIVATE_KEYS for key in names):
        return None
    if "content_summary" in names and name not in _PUBLIC_SUMMARY_KEYS | {"content_summary"}:
        return None
    if value is None:
        return (
            "typed_owned_reference"
            if name in _UUID_FIELDS | {"decision", "repair_source", "publication_resolution"}
            else None
        )
    if type(value) is bool:
        return "bounded_execution_number" if name in _BOOL_FIELDS else None
    if type(value) is int:
        return (
            "bounded_execution_number"
            if name in _NUMBER_FIELDS and 0 <= value <= 10485760
            else None
        )
    if not isinstance(value, str):
        return None
    if name in _UUID_FIELDS:
        try:
            return (
                "typed_owned_reference" if UUID(value).int and str(UUID(value)) == value else None
            )
        except ValueError:
            return None
    if name.endswith(("checksum", "digest", "hash")) and re.fullmatch("[0-9a-f]{64}", value):
        return "reference_digest"
    if name in {"deadline", "deadline_at", "observed_at", "expires_at"}:
        try:
            parsed = datetime.fromisoformat(value)
            return "governed_deadline" if parsed.tzinfo is not None else None
        except ValueError:
            return None
    if name == "logical_step" and (
        value == "initial-plan" or re.fullmatch(r"input-plan-[1-9][0-9]*", value)
    ):
        return "fixed_business_literal"
    if name == "call_key" and re.fullmatch(r"model\.[0-9a-f]{64}", value):
        return "reference_digest"
    if name == "trace_id" and re.fullmatch("[0-9a-f]{32}", value):
        return "typed_owned_reference"
    if name == "reason_code":
        return "fixed_business_literal" if value in _REASONS else None
    if names[-2:] == ["content_summary", "profile"] and value in {
        TASK_DELIVERY_V3_SOURCE,
        TASK_DELIVERY_V4_SOURCE,
        TASK_DELIVERY_V5_SOURCE,
    }:
        return "fixed_business_literal"
    literals: dict[str, set[str]] = {
        "owner_type": {"task"},
        "purpose": {"formal", "evaluation", "sandbox"},
        "operation": {"understand", "route", "plan", "explain", "repair"},
        "kind": {
            "employee_release",
            "model_policy",
            "skill",
            "tool",
            "connector",
            "connector_environment",
            "workflow",
            "position",
        },
        "state": {"candidate", "failed", "unknown", "busy"},
        "result": {"checked_candidate", "invalid"},
        "risk_level": {"low", "medium", "high", "critical"},
        "disposition": {"execute", "request_input", "request_approval", "handoff", "refuse"},
        "outcome": {"abandoned", "no_delivery", "manual_handled"},
        "schema_key": {
            "gridcrew.agent.acceptance-decision.v1",
            "gridcrew.agent.acceptance-decision.v2",
            "gridcrew.agent.acceptance-decision.v3",
        },
        "profile": {"gridcrew.task.agent.delivery.v1", "gridcrew.task.agent.delivery.v2"},
        "read_execution_profile": {READ_EXECUTION_PROFILE},
    }
    return "fixed_business_literal" if value in literals.get(name, set()) else None


@dataclass(frozen=True)
class _Original:
    value: Any
    family: MemberSourceFamily
    checksum: str
    profile: Literal["business", "patch", "patch_list", "trace", "startup_memo"] = "business"
    native_references: tuple[tuple[str, str], ...] = ()
    step_paths: frozenset[StepPath] = frozenset()
    exact_wire: bool = False


@dataclass(frozen=True, slots=True)
class ApprovalMemberActivity:
    scheduled_event_id: int
    activity_id: str
    activity_type: str
    task_queue: str


@dataclass(frozen=True, slots=True)
class ApprovalMemberExecution:
    """Private view of the exact child History already checked against Temporal Describe."""

    target: EvaluationNativeTarget
    started_at: datetime
    closed_at: datetime
    first_run_id: str
    activities: tuple[ApprovalMemberActivity, ...]


_APPROVAL_ACTIVITY_QUEUES = {
    f"gridcrew.execution.approval.{phase}.v1": {_CONTROL_QUEUE}
    for phase in ("begin", "decide", "timeout")
}


def _patches(*, approval: bool = False) -> frozenset[str]:
    """Literal patch identities in the actual pinned Task implementation only."""
    values: set[str] = set()
    names = ("approval.py",) if approval else ("task.py", "task_agent.py", "task_agent_reads.py")
    for name in names:
        tree = ast.parse(files("gridcrew_temporal_workflows").joinpath(name).read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"patched", "deprecate_patch"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                values.add(node.args[0].value)
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and any(
                    isinstance(target, ast.Name) and target.id.endswith("PATCH")
                    for target in node.targets
                )
            ):
                values.add(node.value.value)
    return frozenset(values)


def _payload_originals(
    native: EvaluationCaseNativeSources,
    sources: EvaluationCasePreparationSources,
    delivery: EvaluationCaseDeliverySources | None,
) -> tuple[dict[tuple[str, int, str], _Original], bool]:
    """Reuse the full original-reader comparisons before claiming their native DTOs."""
    checks: dict[str, Any] = {
        "preparation": observe_history_preparation_contents(native, sources),
        "control": observe_history_control_contents(native, sources),
        "plan": observe_history_plan_contents(native, sources),
        "cognition": observe_history_cognition_contents(native, sources),
        "registration": observe_history_registration_contents(native, sources),
        "task_start": observe_history_task_input_contents(native, sources),
    }
    if delivery is not None:
        checks["delivery"] = observe_history_delivery_contents(native, delivery)
    failed = any(getattr(check, "violation_codes", ()) for check in checks.values())
    families = {
        "preparation": "preparation",
        "resume": "preparation",
        "restore": "preparation",
        "compensation": "control",
        "compensation_pending": "control",
        "plan": "plan",
        "cognition": "cognition",
        "record_result": "registration",
        "run_registration": "task_start",
        "delivery": "delivery",
    }
    result: dict[tuple[str, int, str], _Original] = {}
    for run in native.runs:
        run_id = run.target.run_id
        for opening in sources.human_openings:
            if opening.native_run_id != run_id:
                continue
            request = opening.request
            scope = request.decision.inputs.context.scope
            if (
                scope.tenant_id,
                scope.organization_id,
                scope.workspace_id,
                request.decision.task_id,
            ) != (
                run.target.tenant_id,
                run.target.organization_id,
                run.target.workspace_id,
                run.target.task_id,
            ):
                raise InvalidMutation("Human opening belongs to another original Task")
            context = request.decision.inputs.context
            revision = context.input_revision
            response: OpenInputRequestInput | TaskAgentApprovalReference
            if isinstance(request, TaskAgentInputOpenRequest):
                kind = "gridcrew.task.agent.open_input.v1"
                identity = f"m3-input-open-{request.input_round}-{context.logical_step}"
                response = request.opened_input()
            else:
                kind = "gridcrew.task.agent.prepare_approval.v1"
                identity = f"m3-approval-prepare-{revision}"
                frames = [
                    f
                    for f in sources.approval_frames
                    if f.parent.run_id == run_id
                    and f.preparation.document_checksum == opening.source_checksum
                    and f.round == request.round
                ]
                if len(frames) != 1:
                    continue
                response = frames[0].preparation
            for activity in run.activities:
                if (activity.activity_type, activity.activity_id) != (kind, identity):
                    continue
                for suffix, carrier_value in (("input", request), ("result", response)):
                    key = (run_id, activity.scheduled_event_id, suffix)
                    if key in result:
                        raise InvalidMutation("Human opening has more than one original owner")
                    result[key] = _Original(
                        carrier_value,
                        "control",
                        opening.source_checksum,
                        step_paths=frozenset({("profile",)})
                        if isinstance(request, TaskAgentApprovalOpenRequest) and suffix == "result"
                        else frozenset(),
                        exact_wire=True,
                    )
        if checks["task_start"].status == "verified" and run.original_start_input is not None:
            result[run_id, 1, "input"] = _Original(
                run.original_start_input, "task_start", sources.source_checksum
            )
        for activity in run.activities:
            fact = activity.fact
            if fact is None:
                continue
            family = families.get(fact.kind)
            if family is None or family not in checks or checks[family].status != "verified":
                continue
            source_sha = (
                payload_checksum(delivery.model_dump(mode="json"))
                if family == "delivery" and delivery
                else sources.source_checksum
            )
            fact_request = getattr(fact, "request", None)
            if fact_request is not None:
                result[run_id, activity.scheduled_event_id, "input"] = _Original(
                    fact_request, cast(MemberSourceFamily, family), source_sha
                )
            if activity.state == "completed":
                value = getattr(fact, "original_result", getattr(fact, "result", None))
                if hasattr(fact, "result_is_none") and fact.result_is_none is True:
                    value = None
                if value is not None or getattr(fact, "result_is_none", None) is True:
                    result[run_id, activity.scheduled_event_id, "result"] = _Original(
                        value, cast(MemberSourceFamily, family), source_sha
                    )
        if (
            delivery is not None
            and checks["delivery"].status == "verified"
            and run.original_result is not None
        ):
            result[run_id, -1, "result"] = _Original(
                run.original_result, "delivery", payload_checksum(delivery.model_dump(mode="json"))
            )
    return result, failed


def reconcile_history_member_claims(
    inventory: NativeHistoryMemberInventory,
    claims: tuple[HistoryMemberClaim, ...],
    *,
    violation_codes: tuple[MemberViolation, ...] = (),
    unverified_codes: tuple[MemberUnverified, ...] = (),
) -> HistoryRunMemberClaims:
    """Explicit exact-set accounting; no set conversion may conceal duplicate consumption."""
    original = {member.member_id: member for member in inventory.members}
    counts = Counter(claim.member_id for claim in claims)
    unexpected = tuple(sorted(set(counts) - set(original)))
    duplicate = tuple(sorted(key for key, value in counts.items() if value != 1))
    mismatch = tuple(
        sorted(
            {
                claim.member_id
                for claim in claims
                if claim.member_id in original
                and claim.value_checksum != original[claim.member_id].value_checksum
            }
        )
    )
    absent = tuple(sorted(set(original) - set(counts)))
    unknown: set[MemberUnverified] = set(unverified_codes)
    if not inventory.walk_complete:
        unknown.add("member_inventory_incomplete")
    if absent:
        unknown.add("members_without_allowed_source")
    if unexpected or duplicate or mismatch:
        unknown.add("member_claim_inventory_differs")
    violations = tuple(
        sorted(
            set(violation_codes)
            | ({"native_member_violation"} if inventory.violation_codes else set())
        )
    )
    return HistoryRunMemberClaims(
        namespace=inventory.owner.namespace,
        workflow_id=inventory.owner.workflow_id,
        run_id=inventory.owner.run_id,
        history_checksum=inventory.expected_history_checksum,
        inventory_checksum=inventory.members_checksum,
        member_count=len(inventory.members),
        claims=claims,
        unclaimed_member_ids=absent,
        duplicate_member_ids=duplicate,
        unexpected_member_ids=unexpected,
        mismatched_member_ids=mismatch,
        status="failed"
        if violations
        else "not_recheckable"
        if unknown or not claims
        else "covered",
        violation_codes=cast(tuple[MemberViolation, ...], violations),
        unverified_codes=tuple(sorted(unknown)),
    )


def _json_expected(
    value: Any, keys: tuple[str | int, ...] = (), *, step_paths: frozenset[StepPath] = frozenset()
) -> dict[tuple[tuple[str, int | None, str | None], ...], tuple[str, bytes, MemberSemantic | None]]:
    result: dict[
        tuple[tuple[str, int | None, str | None], ...], tuple[str, bytes, MemberSemantic | None]
    ] = {}

    def walk(
        node: Any,
        path: tuple[tuple[str, int | None, str | None], ...],
        names: tuple[str | int, ...],
    ) -> None:
        if isinstance(node, dict):
            ordered = sorted(node)
            result[path] = (
                "json_object",
                member_canonical_bytes({"keys": [_key(name) for name in ordered]}),
                "fixed_contract_key",
            )
            for index, name in enumerate(ordered):
                digest = _key(name)
                allowed_key = "content_summary" not in names or name in _PUBLIC_SUMMARY_KEYS
                result[(*path, ("json_key", index, digest))] = (
                    "json_key",
                    name.encode(),
                    "fixed_contract_key" if allowed_key else None,
                )
                walk(node[name], (*path, ("json_value", index, digest)), (*names, name))
        elif isinstance(node, (tuple, list)):
            result[path] = (
                "json_array",
                member_canonical_bytes({"length": len(node)}),
                "fixed_contract_key",
            )
            for index, item in enumerate(node):
                walk(item, (*path, ("json_item", index, None)), (*names, index))
        else:
            meaning: MemberSemantic | None = (
                "fixed_business_literal" if names in step_paths else _semantic(node, names)
            )
            result[path] = ("json_scalar", member_canonical_bytes(node), meaning)

    walk(value, (), keys)
    return result


def _payload_claims(
    payload: NativeHistoryMember,
    members: tuple[NativeHistoryMember, ...],
    original: _Original,
) -> list[HistoryMemberClaim]:
    value = (
        original.value.model_dump(mode="json")
        if hasattr(original.value, "model_dump")
        else original.value
    )
    expected = _json_expected(value, step_paths=original.step_paths)
    reference_values = dict(original.native_references)
    for key, (kind, raw, meaning) in list(expected.items()):
        if kind != "json_scalar" or meaning is not None or not key:
            continue
        # Names and values both come from the independent target, rather than
        # treating every string accepted by NativeReference as public text.
        for name, text in reference_values.items():
            if key[-1][2] == _key(name) and raw == member_canonical_bytes(text):
                expected[key] = (kind, raw, "typed_owned_reference")
    if original.profile != "business":
        for key, (kind, raw, _meaning) in list(expected.items()):
            if kind == "json_scalar":
                expected[key] = (
                    kind,
                    raw,
                    "fixed_runtime_protocol"
                    if original.profile in {"patch", "patch_list"}
                    else "typed_owned_reference",
                )
    if value is None and original.profile == "business":
        # An independently recorded empty return is a protocol fact. Other
        # business scalars need their own outlet semantics, even when equal.
        expected[()] = ("json_scalar", member_canonical_bytes(value), "fixed_business_literal")
    prefix = _path(payload)
    children = [
        member
        for member in members
        if _path(member)[: len(prefix)] == prefix and member.event_id == payload.event_id
    ]
    claims: list[HistoryMemberClaim] = []
    actual_keys: set[tuple[tuple[str, int | None, str | None], ...]] = set()
    fully_allowed = True
    for member in children:
        if not member.kind.startswith("json_"):
            continue
        relative = member.path[len(payload.path) :]
        if not relative or relative[0].field_descriptor != "temporal.api.common.v1.Payload.data":
            fully_allowed = False
            continue
        key = tuple((part.kind, part.ordinal, part.key_checksum) for part in relative[1:])
        wanted = expected.get(key)
        if (
            wanted is None
            or wanted[0] != member.kind
            or hashlib.sha256(wanted[1]).hexdigest() != member.value_checksum
            or wanted[2] is None
        ):
            fully_allowed = False
            continue
        actual_keys.add(key)
        claims.append(
            HistoryMemberClaim(
                member_id=member.member_id,
                value_checksum=member.value_checksum,
                source_family=original.family,
                source_checksum=original.checksum,
                semantic=wanted[2],
            )
        )
    fully_allowed = fully_allowed and actual_keys == set(expected)
    # binary/null carries no decoded JSON tree. It is only allowed for an
    # independently proved empty return, never because decoding failed.
    try:
        description = json.loads(_raw(payload))
    except (ValueError, TypeError):
        return claims
    binary_null = (
        description
        == {"encoding_base64": base64.b64encode(b"binary/null").decode(), "data_bytes": 0}
        and value is None
    )
    metadata_keys = [
        _text(member)
        for member in children
        if member.kind == "map_key" and member.descriptor.endswith("Payload.metadata.key")
    ]
    if metadata_keys != ["encoding"] and not (
        original.profile == "patch_list" and metadata_keys == ["encoding", "type"]
    ):
        return claims
    if not fully_allowed and not binary_null:
        return claims
    for member in children:
        if member.kind.startswith("json_"):
            continue
        if member.kind == "scalar" and member.descriptor.endswith("Payload.metadata"):
            continue
        claims.append(
            HistoryMemberClaim(
                member_id=member.member_id,
                value_checksum=member.value_checksum,
                source_family=original.family,
                source_checksum=original.checksum,
                semantic="complete_allowed_payload",
            )
        )
    return claims


def _member_integer(member: NativeHistoryMember) -> int | None:
    if member.value_encoding not in {"int", "uint", "enum"}:
        return None
    try:
        return int(_raw(member))
    except ValueError:
        return None


def _carrier(
    run: EvaluationNativeRun | ApprovalMemberExecution,
    inventory: NativeHistoryMemberInventory,
    payload: NativeHistoryMember,
    originals: dict[tuple[str, int, str], _Original],
    runtime: HistoryRuntimeMemberSources | None = None,
    *,
    wire: EvaluationHistoryWire,
) -> _Original | None:
    descriptors = [part.field_descriptor or "" for part in payload.path]
    name = next(
        (
            name
            for name in descriptors
            if name.endswith(("EventAttributes.input", "EventAttributes.result"))
        ),
        None,
    )
    if name is not None:
        suffix = name.rsplit(".", 1)[-1]
        scheduled: int | None = payload.event_id
        if "ActivityTaskCompleted" in name:
            reference = next(
                (
                    member
                    for member in inventory.members
                    if member.event_id == payload.event_id
                    and member.kind == "scalar"
                    and member.descriptor.endswith(
                        "ActivityTaskCompletedEventAttributes.scheduled_event_id"
                    )
                ),
                None,
            )
            scheduled = _member_integer(reference) if reference else None
        elif "WorkflowExecutionCompleted" in name:
            scheduled = -1
        original = originals.get(
            (run.target.run_id, scheduled if scheduled is not None else -2, suffix)
        )
        if original is not None:
            references = [
                ("namespace", run.target.namespace),
                ("workflow_id", run.target.workflow_id),
                ("run_id", run.target.run_id),
            ]
            if run.target.parent_run_id is not None:
                references.append(("parent_run_id", run.target.parent_run_id))
            if original.exact_wire:
                event = wire.event(
                    base64.b64decode(
                        inventory.events[payload.event_index].raw_event_base64, validate=True
                    )
                )
                attr = event.WhichOneof("attributes")
                wanted = wire.payloads(original.value)
                if attr is None or getattr(getattr(event, attr), suffix, None) != wanted:
                    return None
                references.extend(
                    (
                        ("workflow_build_id", run.target.workflow_build_id),
                        ("workflow_task_queue", _WORKFLOW_QUEUE),
                        ("workflow_type", "DigitalEmployeeTaskWorkflow"),
                    )
                )
            return replace(original, native_references=tuple(references))
        return None
    # Exactly the four server-owned startup memo facts; arbitrary memo/search
    # fields do not become authorized merely by being representable as JSON.
    memo = {
        "gridcrew_tenant_id": str(run.target.tenant_id),
        "gridcrew_task_id": str(run.target.task_id),
        "gridcrew_release_checksum": run.target.release_checksum,
        "gridcrew_input_digest": run.target.input_digest,
    }
    for part in payload.path:
        if (
            not isinstance(run, ApprovalMemberExecution)
            and part.kind == "map_value"
            and (part.field_descriptor or "").endswith("Memo.fields")
        ):
            key = next((name for name in memo if _key(name) == part.key_checksum), None)
            if key is not None:
                return _Original(
                    memo[key],
                    "sdk_fixed",
                    payload_checksum(run.target.model_dump(mode="json")),
                    "startup_memo",
                )
    # SDK patch markers/search attributes may contain only literal identities
    # from the exact installed workflow source, never a shape-compatible code.
    raw_data = next(
        (
            member
            for member in inventory.members
            if member.event_id == payload.event_id
            and member.kind == "scalar"
            and member.descriptor.endswith("Payload.data")
            and _path(member)[: len(payload.path)] == _path(payload)
        ),
        None,
    )
    if raw_data is None:
        return None
    try:
        decoded = json.loads(_raw(raw_data))
    except (ValueError, TypeError):
        return None
    for part in payload.path:
        descriptor = part.field_descriptor or ""
        if part.kind != "map_value":
            continue
        if (
            descriptor.endswith("MarkerRecordedEventAttributes.details")
            and part.key_checksum == _key("patch-data")
            and isinstance(decoded, dict)
            and set(decoded) == {"id", "deprecated"}
            and decoded["id"] in _patches(approval=isinstance(run, ApprovalMemberExecution))
            and decoded["deprecated"] is False
        ):
            return _Original(
                decoded, "sdk_fixed", history_member_claims_verifier_checksum(), "patch"
            )
        if (
            descriptor.endswith("SearchAttributes.indexed_fields")
            and part.key_checksum == _key("TemporalChangeVersion")
            and isinstance(decoded, list)
            and decoded
            and all(
                isinstance(value, str)
                and value in _patches(approval=isinstance(run, ApprovalMemberExecution))
                for value in decoded
            )
        ):
            return _Original(
                decoded, "sdk_fixed", history_member_claims_verifier_checksum(), "patch_list"
            )
        if (
            descriptor.endswith("Header.fields")
            and part.key_checksum == _key("_tracer-data")
            and runtime is not None
            and isinstance(decoded, dict)
            and set(decoded) == {"traceparent"}
            and isinstance(decoded["traceparent"], str)
            and re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-(00|01)", decoded["traceparent"])
            and decoded["traceparent"] in runtime.traceparents
        ):
            return _Original(decoded, "sdk_identity", runtime.source_checksum, "trace")
    return None


def _input_timer_sources(
    run_id: str,
    inventory: NativeHistoryMemberInventory,
    originals: dict[tuple[str, int, str], _Original],
    *,
    wire: EvaluationHistoryWire,
) -> dict[int, str]:
    inputs = {
        scheduled: original
        for (rid, scheduled, side), original in originals.items()
        if rid == run_id and side == "result" and isinstance(original.value, OpenInputRequestInput)
    }
    if not inputs:
        return {}
    events = [
        wire.event(base64.b64decode(e.raw_event_base64, validate=True)) for e in inventory.events
    ]
    timers = [e for e in events if e.HasField("timer_started_event_attributes")]
    if len(timers) != 1:
        return {}
    event = timers[0]
    timer = event.timer_started_event_attributes
    if timer.timer_id != "1" or not 1 <= timer.workflow_task_completed_event_id < event.event_id:
        return {}
    wft = events[
        timer.workflow_task_completed_event_id - 1
    ].workflow_task_completed_event_attributes
    if not 1 <= wft.started_event_id < timer.workflow_task_completed_event_id:
        return {}
    tick = events[wft.started_event_id - 1]
    if not tick.HasField("workflow_task_started_event_attributes"):
        return {}
    matched = []
    for e in events[: wft.started_event_id - 1]:
        result = e.activity_task_completed_event_attributes
        opening = inputs.get(result.scheduled_event_id)
        if opening and result.result == wire.payloads(opening.value):
            matched.append(opening)
    if len(matched) != 1:
        return {}
    original = matched[0]
    clock = tick.event_time.ToNanoseconds() / 1e9
    delay = max(
        (original.value.deadline_at - datetime.fromtimestamp(clock, UTC)).total_seconds(), 0.0
    )
    duration = int(round((clock + delay) - clock, 3) * 1e9)
    if timer.start_to_fire_timeout.ToNanoseconds() != duration:
        return {}
    bound = {event.event_id: original.checksum}
    for e in events[event.event_id :]:
        canceled = e.timer_canceled_event_attributes
        if (canceled.started_event_id, canceled.timer_id) == (event.event_id, timer.timer_id):
            bound[e.event_id] = original.checksum
    return bound


_WORKER_FIELDS = {
    "temporal.api.common.v1.WorkerVersionStamp.build_id",
    "temporal.api.taskqueue.v1.TaskQueue.name",
    "temporal.api.taskqueue.v1.TaskQueue.normal_name",
}


def _registered_worker_field(
    event: Any,
    run: EvaluationNativeRun | ApprovalMemberExecution,
    runtime: HistoryRuntimeMemberSources,
    descriptor: str,
    text: str,
    *,
    wire: EvaluationHistoryWire,
) -> bool | None:
    """Return None for normal queues, which follow the existing fixed queue contract."""
    if descriptor.endswith("WorkerVersionStamp.build_id"):
        slot = event.WhichOneof("attributes")
        if slot in {
            "workflow_task_started_event_attributes",
            "workflow_task_completed_event_attributes",
        }:
            owner, queue, kind = getattr(event, slot).identity, _WORKFLOW_QUEUE, "workflow"
        elif slot == "activity_task_started_event_attributes":
            started = event.activity_task_started_event_attributes
            activity = next(
                (a for a in run.activities if a.scheduled_event_id == started.scheduled_event_id),
                None,
            )
            queues = (
                _APPROVAL_ACTIVITY_QUEUES
                if isinstance(run, ApprovalMemberExecution)
                else _ACTIVITY_QUEUES
            )
            if activity is None or activity.task_queue not in queues.get(
                activity.activity_type, set()
            ):
                return False
            owner, queue, kind = started.identity, activity.task_queue, "activity"
        else:
            return False
        return any(
            (p.identity, p.task_queue, p.queue_type, p.build_id) == (owner, queue, kind, text)
            for p in runtime.pollers
        )
    sticky = event.workflow_task_scheduled_event_attributes.task_queue
    if not wire.is_sticky_queue(sticky.kind):
        return None
    identity, _, _suffix = sticky.name.rpartition("-")
    return (
        sticky.normal_name == _WORKFLOW_QUEUE
        and sticky.name in runtime.sticky_queues
        and text == getattr(sticky, descriptor.rsplit(".", 1)[-1])
        and any(
            (p.identity, p.task_queue, p.queue_type) == (identity, sticky.normal_name, "workflow")
            for p in runtime.pollers
        )
    )


def _framework_semantic(
    member: NativeHistoryMember,
    run: EvaluationNativeRun | ApprovalMemberExecution,
    inventory: NativeHistoryMemberInventory,
    runtime: HistoryRuntimeMemberSources | None,
    originals: dict[tuple[str, int, str], _Original] | None = None,
    withdrawal: WithdrawalEvent | None = None,
    registered_event: bool = False,
    *,
    wire: EvaluationHistoryWire,
) -> tuple[MemberSourceFamily, MemberSemantic, str] | None:
    event = inventory.events[member.event_index]
    approval = isinstance(run, ApprovalMemberExecution)
    events = (
        _EVENTS | {"WORKFLOW_EXECUTION_CANCEL_REQUESTED", "WORKFLOW_EXECUTION_CANCELED"}
        if approval
        else _EVENTS
    )
    if (
        not registered_event
        and withdrawal is None
        and (
            event.event_type_name is None
            or event.event_type_name.removeprefix("EVENT_TYPE_") not in events
        )
    ):
        return None
    if (
        withdrawal is not None
        and member.kind == "scalar"
        and any(member.descriptor.endswith("." + field) for field in withdrawal.fields)
    ):
        semantic: MemberSemantic = (
            "native_event_relation"
            if member.descriptor.endswith("event_id")
            else "fixed_runtime_protocol"
            if member.descriptor.endswith("Input.name")
            else "typed_owned_reference"
        )
        return "control", semantic, withdrawal.source.source_checksum
    pin = cast(str, inventory.verifier_checksum)
    target_sha = payload_checksum(run.target.model_dump(mode="json"))
    if member.kind in {"message", "presence", "oneof", "repeated", "map"}:
        return "sdk_structure", "installed_descriptor_structure", pin
    if member.kind == "map_key":
        allowed = {
            "MarkerRecordedEventAttributes.details.key": {"patch-data"},
            "SearchAttributes.indexed_fields.key": {"TemporalChangeVersion"},
            "Header.fields.key": {"_tracer-data"},
            "Memo.fields.key": {
                "gridcrew_tenant_id",
                "gridcrew_task_id",
                "gridcrew_release_checksum",
                "gridcrew_input_digest",
            },
        }
        if any(
            member.descriptor.endswith(suffix) and _text(member) in keys
            for suffix, keys in allowed.items()
        ):
            return "sdk_fixed", "fixed_runtime_protocol", pin
        return None
    if member.kind != "scalar":
        return None
    number = _member_integer(member)
    descriptor = member.descriptor
    field = descriptor.rsplit(".", 1)[-1]
    if descriptor == "temporal.api.history.v1.HistoryEvent.event_id":
        return (
            ("sdk_sequence", "native_event_relation", pin)
            if number == event.event_index + 1 == event.event_id
            else None
        )
    if descriptor == "temporal.api.history.v1.HistoryEvent.event_type":
        return ("sdk_fixed", "fixed_runtime_protocol", pin) if number == event.event_type else None
    if field.endswith("event_id"):
        # IDs must point backwards into this exact, gap-free History. The
        # locked protocol identifies each relationship; positive values alone
        # are not accepted as ownership evidence.
        if number is None or not 1 <= number < event.event_id:
            return None
        referenced = inventory.events[number - 1]
        owner_type = descriptor.rsplit(".", 1)[0].rsplit(".", 1)[-1]
        family = (
            "ACTIVITY_TASK"
            if owner_type.startswith("ActivityTask")
            else "WORKFLOW_TASK"
            if owner_type.startswith("WorkflowTask")
            else "TIMER"
            if owner_type.startswith("Timer")
            else None
        )
        expected = (
            "WORKFLOW_TASK_COMPLETED"
            if field == "workflow_task_completed_event_id"
            else family + "_SCHEDULED"
            if field == "scheduled_event_id" and family
            else family + "_STARTED"
            if field == "started_event_id" and family
            else None
        )
        return (
            ("sdk_sequence", "native_event_relation", pin)
            if expected and referenced.event_type_name == "EVENT_TYPE_" + expected
            else None
        )
    if descriptor.startswith("google.protobuf.Timestamp."):
        # Actual event/SDK clock facts are public protocol metadata. Constrain
        # seconds to the closed native run; nanoseconds to the timestamp type.
        if number is None:
            return None
        if field == "nanos" and 0 <= number < 1000000000:
            return "sdk_clock", "native_run_clock", target_sha
        if (
            field == "seconds"
            and run.closed_at is not None
            and int(run.started_at.timestamp()) <= number <= int(run.closed_at.timestamp())
        ):
            return "sdk_clock", "native_run_clock", target_sha
        return None
    if originals and (
        descriptor.endswith("RetryPolicy.non_retryable_error_types")
        or (descriptor == "google.protobuf.Duration.seconds" and number == 600)
    ):
        cleanup = originals.get((run.target.run_id, event.event_id, "input"))
        if (
            cleanup
            and cleanup.family == "control"
            and event.event_type_name == "EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"
        ):
            native_event = wire.event(base64.b64decode(event.raw_event_base64, validate=True))
            scheduled = native_event.activity_task_scheduled_event_attributes
            if (
                scheduled.activity_type.name
                in {
                    "gridcrew.task.agent.compensate.v1",
                    "gridcrew.execution.task.compensate_result.v1",
                }
                and scheduled.task_queue.name == _CONTROL_QUEUE
            ):
                if (
                    descriptor.endswith("RetryPolicy.non_retryable_error_types")
                    and tuple(scheduled.retry_policy.non_retryable_error_types)
                    == ("GridCrewInvalidTaskFact",)
                    and member.path[-1].ordinal == 0
                    and _text(member) == "GridCrewInvalidTaskFact"
                ):
                    return "control", "fixed_runtime_protocol", cleanup.checksum
                if (
                    number == 600
                    and any(
                        (p.field_descriptor or "").endswith(
                            (
                                "ActivityTaskScheduledEventAttributes.schedule_to_close_timeout",
                                "ActivityTaskScheduledEventAttributes.schedule_to_start_timeout",
                            )
                        )
                        for p in member.path
                    )
                    and scheduled.schedule_to_close_timeout.ToNanoseconds() == 600_000_000_000
                    and scheduled.schedule_to_start_timeout == scheduled.schedule_to_close_timeout
                ):
                    return "control", "fixed_runtime_protocol", cleanup.checksum
    if descriptor.startswith("google.protobuf.Duration."):
        if number is not None and (
            (field == "seconds" and 0 <= number <= 300)
            or (field == "nanos" and 0 <= number < 1000000000)
        ):
            return "sdk_fixed", "fixed_runtime_protocol", pin
        return None
    if member.value_encoding == "enum":
        return "sdk_fixed", "fixed_runtime_protocol", pin
    if member.value_encoding in {"int", "uint", "bool", "float32", "float64"}:
        # No business JSON value reaches this branch. These are actual locked
        # protocol counters/flags, not values from an arbitrary user map.
        return "sdk_fixed", "fixed_runtime_protocol", pin
    text = _text(member)
    if text is None:
        return None
    if (
        descriptor
        in {
            "temporal.api.history.v1.ActivityTaskStartedEventAttributes.request_id",
            "temporal.api.history.v1.WorkflowTaskStartedEventAttributes.request_id",
        }
        and runtime is not None
        and runtime.task_starts
    ):
        start = wire.event(base64.b64decode(event.raw_event_base64, validate=True))
        kind = start.WhichOneof("attributes")
        if kind == "activity_task_started_event_attributes":
            scheduled_id = start.activity_task_started_event_attributes.scheduled_event_id
        elif kind == "workflow_task_started_event_attributes":
            scheduled_id = start.workflow_task_started_event_attributes.scheduled_event_id
        else:
            return None
        if not 1 <= scheduled_id < start.event_id:
            return None
        scheduling_event = wire.event(
            base64.b64decode(inventory.events[scheduled_id - 1].raw_event_base64, validate=True)
        )
        source = matched_task_start(start, text, runtime.task_starts, scheduling_event)
        if source:
            origin = next(
                item.origin for item in runtime.task_starts if item.source_checksum == source
            )
            field = "pending_server_cache" if origin == "server_cache" else "pending_database_row"
            return (
                "sdk_identity",
                "owned_runtime_identity",
                payload_checksum({field: source, "worker_window": runtime.source_checksum}),
            )
        return None
    activity = next(
        (item for item in run.activities if item.scheduled_event_id == event.event_id), None
    )
    queues = _APPROVAL_ACTIVITY_QUEUES if approval else _ACTIVITY_QUEUES
    if descriptor == "temporal.api.common.v1.RetryPolicy.non_retryable_error_types":
        if (
            activity is None
            or activity.activity_type not in (queues if approval else _STANDARD_RETRY_ACTIVITIES)
            or event.event_type_name != "EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"
        ):
            return None
        scheduled = wire.event(
            base64.b64decode(event.raw_event_base64, validate=True)
        ).activity_task_scheduled_event_attributes
        ordinal = member.path[-1].ordinal
        if (
            scheduled.activity_type.name == activity.activity_type
            and tuple(scheduled.retry_policy.non_retryable_error_types) == _STANDARD_RETRY_ERRORS
            and ordinal is not None
            and 0 <= ordinal < len(_STANDARD_RETRY_ERRORS)
            and text == _STANDARD_RETRY_ERRORS[ordinal]
        ):
            return "sdk_fixed", "fixed_runtime_protocol", history_member_claims_verifier_checksum()
        return None
    if (
        descriptor.endswith("ActivityType.name")
        and activity is not None
        and activity.activity_type in queues
        and text == activity.activity_type
    ):
        return "sdk_fixed", "fixed_runtime_protocol", target_sha
    if descriptor.endswith("WorkflowType.name") and text == (
        "HumanApprovalWorkflow" if approval else "DigitalEmployeeTaskWorkflow"
    ):
        return "sdk_fixed", "fixed_runtime_protocol", target_sha
    if runtime is not None and runtime.pollers and descriptor in _WORKER_FIELDS:
        native_event = wire.event(base64.b64decode(event.raw_event_base64, validate=True))
        matched = _registered_worker_field(native_event, run, runtime, descriptor, text, wire=wire)
        if matched is not None:
            return (
                ("sdk_identity", "owned_runtime_identity", runtime.source_checksum)
                if matched
                else None
            )
    if (
        descriptor.endswith("TaskQueue.name")
        and text == (activity.task_queue if activity else _WORKFLOW_QUEUE)
        and (activity is None or text in queues.get(activity.activity_type, set()))
    ):
        return "sdk_fixed", "fixed_runtime_protocol", target_sha
    if field in {"build_id", "binary_checksum"} and text == run.target.workflow_build_id:
        return "sdk_fixed", "fixed_runtime_protocol", target_sha
    if field in {
        "workflow_id",
        "run_id",
        "first_execution_run_id",
        "original_execution_run_id",
    } and text in {run.target.workflow_id, run.target.run_id, run.first_run_id}:
        return "sdk_fixed", "typed_owned_reference", target_sha
    if field == "activity_id" and activity is not None and text == activity.activity_id:
        position = next(
            index for index, item in enumerate(run.activities, start=1) if item is activity
        )
        if text == str(position) and activity.activity_type in queues:
            return "sdk_fixed", "typed_owned_reference", history_member_claims_verifier_checksum()
        original = (
            originals.get((run.target.run_id, activity.scheduled_event_id, "input"))
            if originals
            else None
        )
        value = original.value if original else None
        if (
            original
            and isinstance(value, TaskPublicationPreviewRequest)
            and activity.activity_type == "gridcrew.task.agent.publication_preview.v1"
            and ("requirement", "step_key") in original.step_paths
        ):
            revision = value.opening.decision.inputs.context.input_revision
            if text == f"m3-publication-preview-{revision}-{value.requirement.step_key}":
                return original.family, "typed_owned_reference", original.checksum
        if original is not None and isinstance(
            value, (TaskAgentInputOpenRequest, TaskAgentApprovalOpenRequest)
        ):
            # The source was selected above by this exact persisted opening and activity ID.
            return original.family, "typed_owned_reference", original.checksum
        inputs = getattr(value, "inputs", value)
        if value is not None and hasattr(value, "decision"):
            inputs = value.decision.inputs
        context = getattr(inputs, "context", None)
        if (
            original is not None
            and isinstance(value, TaskAgentStepRequest)
            and activity.activity_type == "gridcrew.task.agent.execute_step.v1"
            and ("step", "step_key") in original.step_paths
            and text
            == f"m3-capability-{value.decision.inputs.context.input_revision}-{value.step.step_key}"
        ):
            return original.family, "typed_owned_reference", original.checksum
        prefix = {
            "gridcrew.agent.cognitive.model_step.v1": "m3-cognition",
            "gridcrew.task.agent.load_plan.v1": "m3-plan",
            "gridcrew.task.agent.deliver.v1": "m3-delivery",
        }.get(activity.activity_type)
        if (
            original is not None
            and context is not None
            and prefix
            and _semantic(context.logical_step, ("logical_step",)) is not None
            and text == f"{prefix}-{context.input_revision}-{context.logical_step}"
        ):
            return original.family, "typed_owned_reference", original.checksum
        return None
    if field == "sdk_name" and text in {"temporal-python", "sdk-python"}:
        return "sdk_fixed", "fixed_runtime_protocol", pin
    if field == "sdk_version" and text == version("temporalio"):
        return "sdk_fixed", "fixed_runtime_protocol", pin
    if field == "marker_name" and text == "core_patch":
        return "sdk_fixed", "fixed_runtime_protocol", history_member_claims_verifier_checksum()
    if (
        field == "identity"
        and runtime is not None
        and text in (*runtime.worker_identities, *runtime.client_identities)
    ):
        return "sdk_identity", "owned_runtime_identity", runtime.source_checksum
    return None


def observe_history_member_claims(
    native: EvaluationCaseNativeSources,
    preparations: EvaluationCasePreparationSources,
    inventories: tuple[NativeHistoryMemberInventory, ...],
    *,
    wire: EvaluationHistoryWire,
    delivery: EvaluationCaseDeliverySources | None = None,
    capabilities: EvaluationCaseCapabilitySources | None = None,
    runtime_sources: tuple[HistoryRuntimeMemberSources, ...] = (),
) -> HistoryMemberClaimsObservation:
    """Bind every candidate claim to the exact original case and concrete member."""
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    preparations = EvaluationCasePreparationSources.model_validate(preparations.model_dump())
    originals, known_difference = _payload_originals(native, preparations, delivery)
    # Full capability originals are supplied by the existing authorized SQL
    # reader. Older metadata-only sources never authorize their native DTOs.
    if capabilities is not None:
        models = capabilities.decisions.models
        if (
            models.run_id,
            models.run_checksum,
            models.round_number,
            models.case_id,
            models.task_id,
            models.native_source_checksum,
        ) != (
            native.run_id,
            native.run_checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            native_model_source_checksum(native),
        ):
            raise InvalidMutation("History capability originals belong to another original case")
        for run in native.runs:
            for activity in run.activities:
                rows = [
                    row
                    for row in capabilities.native_activities
                    if (row.run_id, row.activity_id, row.scheduled_event_id)
                    == (run.target.run_id, activity.activity_id, activity.scheduled_event_id)
                ]
                if len(rows) != 1:
                    continue
                for suffix in ("request", "result"):
                    value = getattr(rows[0], "original_" + suffix, None)
                    if value is not None:
                        originals[
                            run.target.run_id,
                            activity.scheduled_event_id,
                            "input" if suffix == "request" else "result",
                        ] = _Original(value, "capability", capabilities.sql_source_checksum)
        for key, source in originals.items():
            waiting = checked_human_plan_paths(source.value, capabilities.decisions)
            if waiting:
                originals[key] = replace(
                    source,
                    step_paths=source.step_paths | waiting,
                    checksum=payload_checksum(
                        {
                            "original": source.checksum,
                            "checked_decision": capabilities.decisions.rechecker_checksum,
                            "capability": capabilities.sql_source_checksum,
                        }
                    ),
                )
        if delivery is not None and delivery.verification == "recorded_graph_verified":
            names = verified_step_names(capabilities, delivery)
            for key, source in originals.items():
                if paths := names.paths(source.value):
                    originals[key] = replace(
                        source,
                        step_paths=source.step_paths | paths,
                        checksum=payload_checksum(
                            {"original": source.checksum, "step_names": names.source_checksum}
                        ),
                    )
    collected: list[HistoryRunMemberClaims] = []
    missing: set[MemberUnverified] = set()
    expected_runs = {run.target.run_id for run in native.runs}
    if (
        len(inventories) != len(expected_runs)
        or {item.owner.run_id for item in inventories} != expected_runs
    ):
        missing.add("native_run_member_inventory_differs")
    for run in native.runs:
        matches = [item for item in inventories if item.owner.run_id == run.target.run_id]
        if len(matches) != 1:
            continue
        try:
            inventory = NativeHistoryMemberInventory.model_validate(matches[0].model_dump())
        except (ValueError, TypeError):
            missing.add("native_member_inventory_invalid")
            continue
        target = run.target
        if (
            inventory.owner.tenant_id,
            inventory.owner.task_id,
            inventory.owner.namespace,
            inventory.owner.workflow_id,
            inventory.owner.run_id,
            inventory.owner.target_checksum,
            inventory.expected_history_checksum,
        ) != (
            target.tenant_id,
            target.task_id,
            target.namespace,
            target.workflow_id,
            target.run_id,
            payload_checksum(target.model_dump(mode="json")),
            run.history_checksum,
        ):
            raise InvalidMutation("History member inventory belongs to another original native Run")
        if inventory.verifier_checksum is None:
            collected.append(
                reconcile_history_member_claims(
                    inventory, (), unverified_codes=("native_member_verifier_unavailable",)
                )
            )
            continue
        if inventory.verifier_checksum != history_members_verifier_checksum():
            raise InvalidMutation("History members require their installed complete verifier")
        runtime = [
            item
            for item in runtime_sources
            if (item.namespace, item.workflow_id, item.run_id)
            == (target.namespace, target.workflow_id, target.run_id)
        ]
        claims: dict[str, HistoryMemberClaim] = {}
        withdrawals = withdrawal_events(run, inventory, preparations.withdrawals, wire=wire)
        input_timers = _input_timer_sources(run.target.run_id, inventory, originals, wire=wire)
        for payload in inventory.members:
            if payload.kind != "payload":
                continue
            withdrawal = withdrawals.get(payload.event_id)
            original: _Original | None
            if (
                withdrawal
                and withdrawal.value is not None
                and any(p.field_descriptor == withdrawal.carrier for p in payload.path)
            ):
                # The full converter output matched the checked command/receipt. These
                # are the only non-UUID scalars in its two fixed wire contracts.
                original = _Original(
                    withdrawal.value,
                    "control",
                    withdrawal.source.source_checksum,
                    native_references=(("run_id", target.run_id),),
                    step_paths=frozenset(
                        {
                            ("command_type",),
                            ("phase",),
                            ("result_code",),
                            ("approval_outcome",),
                            ("input_revision",),
                        }
                    ),
                )
            else:
                original = _carrier(
                    run,
                    inventory,
                    payload,
                    originals,
                    runtime[0] if len(runtime) == 1 else None,
                    wire=wire,
                )
            if original is not None:
                for claim in _payload_claims(payload, inventory.members, original):
                    if claim.member_id in claims:
                        raise InvalidMutation("History payload provenance is ambiguous")
                    claims[claim.member_id] = claim
        for member in inventory.members:
            if member.member_id in claims:
                continue
            proof = _framework_semantic(
                member,
                run,
                inventory,
                runtime[0] if len(runtime) == 1 else None,
                originals,
                withdrawals.get(member.event_id),
                wire=wire,
            )
            if (
                proof is None
                and member.kind == "scalar"
                and member.event_id in input_timers
                and (
                    member.descriptor.endswith(
                        (
                            "TimerStartedEventAttributes.timer_id",
                            "TimerCanceledEventAttributes.timer_id",
                        )
                    )
                    or any(
                        (p.field_descriptor or "").endswith(
                            ".TimerStartedEventAttributes.start_to_fire_timeout"
                        )
                        for p in member.path
                    )
                )
            ):
                proof = ("control", "governed_deadline", input_timers[member.event_id])
            if proof is not None:
                family, semantic, checksum = proof
                claims[member.member_id] = HistoryMemberClaim(
                    member_id=member.member_id,
                    value_checksum=member.value_checksum,
                    source_family=family,
                    source_checksum=checksum,
                    semantic=semantic,
                )
        private_text = any(
            member.kind == "json_key" and (_text(member) or "").lower() in _PRIVATE_KEYS
            for member in inventory.members
        )
        violations: set[MemberViolation] = set()
        if known_difference:
            violations.add("independent_original_content_differs")
        if private_text:
            violations.add("private_business_text_in_history")
        collected.append(
            reconcile_history_member_claims(
                inventory,
                tuple(claims.values()),
                violation_codes=tuple(sorted(violations)),
            )
        )
    return HistoryMemberClaimsObservation(
        run_id=native.run_id,
        run_checksum=native.run_checksum,
        round_number=native.round_number,
        case_id=native.case_id,
        task_id=native.task_id,
        native_source_checksum=native_model_source_checksum(native),
        original_source_checksum=payload_checksum(
            {
                "preparations": preparations.model_dump(mode="json"),
                "delivery": delivery.model_dump(mode="json") if delivery else None,
            }
        ),
        verifier_checksum=history_member_claims_verifier_checksum(),
        runs=tuple(collected),
        status="failed"
        if any(run.status == "failed" for run in collected)
        else "not_recheckable"
        if missing or not collected or any(run.status != "covered" for run in collected)
        else "covered",
        unverified_codes=tuple(sorted(missing)),
    )
