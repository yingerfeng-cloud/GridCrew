"""Real IAM and source service; explicit SQL and native History software ports."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationService, ResourceNotFound
from gridcrew_application.authorization import ActorContext, AuthenticationMethod, ScopeType
from gridcrew_application.policy import (
    Action,
    AuthorizationSnapshot,
    PolicyGrant,
    policy_checksum,
)
from gridcrew_application.task_commands import ApprovalDetailRecord, ApprovalRoundRecord
from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryBoundaryObservation,
    NativeHistoryDescendantRun,
    NativeHistoryDescendantSources,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeRun,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)
from gridcrew_domain import ActorType
from gridcrew_persistence.models import Task
from gridcrew_temporal_workflows.evaluation_history_boundary import observe_history_boundary
from temporalio.api.common.v1 import Payload, Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent, WorkflowExecutionStartedEventAttributes

from tests.fixtures.m3_evaluation_native_sources import NativeSourceFixture


class HistoryAuthority:
    """Only IAM/storage/transport ports are simulated; policy evaluation is real."""

    def __init__(self, source: NativeSourceFixture) -> None:
        self.source = source
        self.identity = uuid4()
        self.record: ApprovalDetailRecord | None = ApprovalDetailRecord(
            self.identity,
            source.assignment.task_id,
            "agent_plan",
            (
                ApprovalRoundRecord(
                    self.identity,
                    source.assignment.task_id,
                    1,
                    "execute_agent_plan",
                    "c" * 64,
                    "high",
                    uuid4(),
                    None,
                    datetime(2026, 10, 22, tzinfo=UTC),
                    "rejected",
                    "reject",
                ),
            ),
        )
        self.denied: set[str] = set()
        self.membership_enabled = True
        self.authorization_timeout = False
        self.policy_version = 1
        self.context_change: dict[str, Any] = {}
        self.approval_conditions: dict[str, object] = {}
        self.reads: list[tuple[UUID, UUID]] = []
        self.denials: list[str] = []
        self.transport_events: list[str] = []
        self.transport_limits: list[tuple[int, int]] = []
        self.transport_stages: list[tuple[int, str]] = []
        self.parent_snapshots: dict[int, EvaluationNativeRun] = {}
        self.parent_changes: dict[int, dict[str, Any]] = {}
        self.reread_changes: dict[str, Any] = {}
        self.children_present = True
        self.respect_limits = False
        self.before_authorize: Callable[[], None] | None = None
        self.during_child: Callable[[], None] | None = None
        self.after_authorize: Callable[[], None] | None = None
        self.child_entered: asyncio.Event | None = None
        self.child_release: asyncio.Event | None = None
        self.child_bytes = 1
        self.child_events = 1
        self.include_observation = False
        self.authorization = AuthorizationService(self, self)
        source.task_service._authorization = self.authorization
        source.query_service._authorization = self.authorization
        source.source_service._approvals = self
        source.source_service._native = self

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        if self.authorization_timeout:
            raise TimeoutError("software authorization transport timeout")
        subject, workspace = self.source.subject, self.source.workspace
        if not self.membership_enabled or (args["principal_id"], args["tenant_id"]) != (
            subject.principal_id,
            subject.tenant_id,
        ):
            return None
        context = ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            uuid5(subject.tenant_id, str(subject.principal_id)),
            organization_scope=frozenset({workspace.organization_id}),
            workspace_scope=frozenset({workspace.id}),
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        context = replace(context, **self.context_change)
        actions = tuple(
            action.value
            for action in Action
            if action != Action.APPROVAL_READ and action.value not in self.denied
        )
        grants = [self._grant(actions, {}, "general")]
        if Action.APPROVAL_READ.value not in self.denied:
            grants.append(
                self._grant((Action.APPROVAL_READ.value,), self.approval_conditions, "approval")
            )
        return AuthorizationSnapshot(context, tuple(grants))

    def _grant(
        self, actions: tuple[str, ...], conditions: dict[str, object], name: str
    ) -> PolicyGrant:
        workspace = self.source.workspace
        return PolicyGrant(
            uuid5(self.source.subject.tenant_id, name),
            self.policy_version,
            "allow",
            actions,
            conditions,
            1,
            policy_checksum(effect="allow", actions=actions, conditions=conditions),
            ScopeType.ORGANIZATION,
            organization_scope=frozenset({workspace.organization_id}),
            workspace_scope=frozenset({workspace.id}),
        )

    async def record_denial(self, **args: Any) -> None:
        self.denials.append(args["category"])

    async def get_approval(self, tenant_id: UUID, approval_id: UUID) -> ApprovalDetailRecord | None:
        self.reads.append((tenant_id, approval_id))
        assert tenant_id == self.source.subject.tenant_id
        assert approval_id == self.identity
        return self.record

    async def read_run(
        self,
        target: EvaluationNativeTarget,
        *,
        authorize_child: Callable[[UUID], Awaitable[None]] | None = None,
        max_history_bytes: int = 8388608,
        max_history_events: int = 8192,
        max_descendant_seconds: float = 30,
    ) -> EvaluationNativeRun:
        self.transport_limits.append((max_history_bytes, max_history_events))
        self.transport_stages.append(
            (target.run_generation, "parent" if authorize_child is None else "children")
        )
        if target.run_generation not in self.parent_snapshots:
            snapshot = await self.source.read_run(target)
            snapshot = snapshot.model_copy(
                update=self.parent_changes.get(target.run_generation, {})
            )
            self.parent_snapshots[target.run_generation] = snapshot
        else:
            snapshot = self.parent_snapshots[target.run_generation].model_copy(
                update={
                    "observed_at": datetime.now(UTC),
                    **self.reread_changes,
                }
            )
        descendants = NativeHistoryDescendantSources(
            parent_history_checksum=snapshot.history_checksum,
            verifier_checksum="d" * 64,
            expected_children_checksum="e" * 64,
            expected_child_count=int(self.children_present),
            unverified_codes=("child_authorization_unavailable",) if self.children_present else (),
        )
        snapshot = snapshot.model_copy(update={"descendant_histories": descendants})
        if authorize_child is None:
            if self.source.source_service._approvals is None:
                self.transport_events.append("authorization_unavailable")
            return snapshot
        if self.before_authorize:
            self.before_authorize()
        await authorize_child(self.identity)
        self.transport_events.append("child_io")
        if self.child_entered is not None and self.child_release is not None:
            self.child_entered.set()
            await self.child_release.wait()
        if self.during_child:
            self.during_child()
        await authorize_child(self.identity)
        self.transport_events.append("post_io_authorized")
        if self.after_authorize:
            self.after_authorize()
        snapshot = snapshot.model_copy(
            update={
                "descendant_histories": descendants.model_copy(
                    update={"unverified_codes": ("child_history_unavailable",)}
                ),
            }
        )
        if self.respect_limits and (
            snapshot.history_bytes + self.child_bytes > max_history_bytes
            or snapshot.event_count + self.child_events > max_history_events
        ):
            return snapshot.model_copy(
                update={
                    "descendant_histories": descendants.model_copy(
                        update={"unverified_codes": ("child_history_bound_or_gap",)}
                    ),
                }
            )
        if self.include_observation:
            snapshot = snapshot.model_copy(
                update={
                    "descendant_histories": NativeHistoryDescendantSources(
                        parent_history_checksum=snapshot.history_checksum,
                        verifier_checksum="d" * 64,
                        expected_children_checksum="e" * 64,
                        expected_child_count=1,
                        runs=(
                            NativeHistoryDescendantRun(
                                namespace=target.namespace,
                                workflow_id="software-approval-" + str(target.run_generation),
                                run_id="software-child-" + str(target.run_generation),
                                parent_workflow_id=target.workflow_id,
                                parent_run_id=target.run_id,
                                initiated_event_id=1,
                                previous_run_id=None,
                                status="failed",
                                observation=NativeHistoryBoundaryObservation(
                                    history_checksum="f" * 64,
                                    event_count=self.child_events,
                                    history_bytes=self.child_bytes,
                                    observed_event_count=self.child_events,
                                    verifier_checksum="c" * 64,
                                    walk_complete=True,
                                    field_count=1,
                                    payload_count=0,
                                    coverage_checksum="b" * 64,
                                    unverified_codes=(
                                        "content_source_graph_unbound",
                                        "semantic_scope_unverified",
                                    ),
                                ),
                            ),
                        ),
                    ),
                }
            )
        return snapshot

    async def collect(self) -> Any:
        f = self.source
        return await f.source_service.read_case(f.subject, f.identity, 1, f.assignment.case_id)


async def authority(*, generations: int = 1) -> HistoryAuthority:
    return HistoryAuthority(await NativeSourceFixture.create(generations=generations))


def parent_violation() -> dict[str, Any]:
    """A real raw observer result over explicitly synthetic protobuf bytes."""
    event = HistoryEvent(
        event_id=1,
        event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
        workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
            input=Payloads(
                payloads=[
                    Payload(
                        metadata={"encoding": b"json/plain"},
                        data=b'{"password":"software-fixture-value"}',
                    )
                ]
            ),
        ),
    )
    raw = event.SerializeToString(deterministic=True)
    digest = hashlib.sha256(
        b"gridcrew.native.events.v1\0" + len(raw).to_bytes(4, "big") + raw
    ).hexdigest()
    observation = observe_history_boundary([event], history_checksum=digest)
    assert observation.violation_codes == ("credential_field_material",)
    return {
        "history_checksum": digest,
        "history_bytes": len(raw),
        "event_count": 1,
        "history_boundary": observation,
    }


async def test_child_read_uses_current_approval_permission_and_rechecks_before_return() -> None:
    h = await authority()
    result = await h.collect()
    assert result.assessment == "not_scored"
    # A rejected approval is still a required historical source, and its reader
    # is deliberately independent of the original human approver.
    assert h.record is not None
    assert h.record.rounds[0].approver_principal_id != h.source.subject.principal_id
    assert h.transport_events == ["child_io", "post_io_authorized"]
    assert h.reads == [(h.source.subject.tenant_id, h.identity)] * 3


async def test_task_and_execution_grants_do_not_grant_approval_history_access() -> None:
    h = await authority()
    h.denied.add(Action.APPROVAL_READ.value)
    with pytest.raises(AuthorizationDenied):
        await h.collect()
    assert h.transport_events == []
    assert h.denials


async def test_no_approval_store_passes_no_child_authority_and_makes_no_child_read() -> None:
    h = await authority()
    h.source.source_service._approvals = None
    result = await h.collect()
    assert result.assessment == "not_scored"
    assert h.transport_events == ["authorization_unavailable"] and not h.reads


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("condition", ["resource_owner", "resource_status"])
async def test_real_approval_policy_uses_current_task_owner_and_status(
    allowed: bool, condition: str
) -> None:
    h = await authority()
    row = next(t for t in h.source.rows[Task] if t.id == h.source.assignment.task_id)
    if condition == "resource_owner":
        row.owner_principal_id = h.source.subject.principal_id if allowed else uuid4()
        h.approval_conditions = {condition: "actor"}
    else:
        h.approval_conditions = {condition: ["pending" if allowed else "completed"]}
    if allowed:
        await h.collect()
        assert h.transport_events == ["child_io", "post_io_authorized"]
    else:
        with pytest.raises(AuthorizationDenied):
            await h.collect()
        assert not h.transport_events and h.denials


@pytest.mark.parametrize(
    "field", ["tenant_id", "principal_id", "actor_type", "authentication_method"]
)
async def test_allowed_snapshot_for_a_different_actor_cannot_authorize_child_read(
    field: str,
) -> None:
    h = await authority()
    replacements = {
        "tenant_id": uuid4(),
        "principal_id": uuid4(),
        "actor_type": ActorType.SERVICE,
        "authentication_method": AuthenticationMethod.TRUSTED_SYSTEM,
    }
    assert getattr(h.source.subject, field) != replacements[field]
    h.before_authorize = lambda: h.context_change.update({field: replacements[field]})
    with pytest.raises(AuthorizationDenied):
        await h.collect()
    assert not h.transport_events


@pytest.mark.parametrize("stage", ["before", "during", "final"])
@pytest.mark.parametrize(
    "change", ["missing", "approval_id", "task_id", "round_approval", "round_task"]
)
async def test_actual_approval_and_every_round_must_belong_to_the_exact_task(
    stage: str, change: str
) -> None:
    h = await authority()

    def mutate() -> None:
        assert h.record is not None
        if change == "missing":
            h.record = None
        elif change == "approval_id":
            h.record = replace(h.record, id=uuid4())
        elif change == "task_id":
            h.record = replace(h.record, task_id=uuid4())
        else:
            changed_round = (
                replace(h.record.rounds[0], approval_id=uuid4())
                if change == "round_approval"
                else replace(h.record.rounds[0], task_id=uuid4())
            )
            h.record = replace(h.record, rounds=(changed_round,))

    setattr(
        h,
        {"before": "before_authorize", "during": "during_child", "final": "after_authorize"}[stage],
        mutate,
    )
    with pytest.raises(AuthorizationDenied):
        await h.collect()
    assert ("child_io" in h.transport_events) == (stage != "before")


@pytest.mark.parametrize("stage", ["during", "final"])
@pytest.mark.parametrize(
    "change", ["permission", "membership", "policy_version", "approver", "decision", "owner"]
)
async def test_authority_and_approval_changes_during_collection_deny_the_old_snapshot(
    stage: str, change: str
) -> None:
    h = await authority()

    def mutate() -> None:
        assert h.record is not None
        if change == "permission":
            h.denied.add(Action.APPROVAL_READ.value)
        elif change == "membership":
            h.membership_enabled = False
        elif change == "policy_version":
            h.policy_version += 1
        elif change == "owner":
            row = next(t for t in h.source.rows[Task] if t.id == h.source.assignment.task_id)
            row.owner_principal_id = uuid4()
        else:
            update = (
                {"approver_principal_id": uuid4()}
                if change == "approver"
                else {"decision": "approve"}
            )
            h.record = replace(h.record, rounds=(replace(h.record.rounds[0], **update),))

    setattr(h, "during_child" if stage == "during" else "after_authorize", mutate)
    with pytest.raises(AuthorizationDenied):
        await h.collect()
    assert "child_io" in h.transport_events
    assert ("post_io_authorized" in h.transport_events) == (stage == "final")


@pytest.mark.parametrize("field", ["tenant_id", "organization_id", "workspace_id"])
async def test_current_task_scope_is_reloaded_after_child_io(field: str) -> None:
    h = await authority()
    row = next(t for t in h.source.rows[Task] if t.id == h.source.assignment.task_id)
    h.during_child = lambda: setattr(row, field, uuid4())
    with pytest.raises((AuthorizationDenied, ResourceNotFound)):
        await h.collect()
    assert h.transport_events == ["child_io"]


async def test_revoke_while_child_transport_is_waiting_rejects_before_source_return() -> None:
    h = await authority()
    h.child_entered, h.child_release = asyncio.Event(), asyncio.Event()
    collecting = asyncio.create_task(h.collect())
    try:
        await asyncio.wait_for(h.child_entered.wait(), timeout=5)
        h.denied.add(Action.APPROVAL_READ.value)
    finally:
        h.child_release.set()
    with pytest.raises(AuthorizationDenied):
        await collecting
    assert h.transport_events == ["child_io"] and h.denials


@pytest.mark.parametrize("stage", ["before_authorize", "during_child", "after_authorize"])
async def test_permission_lookup_timeout_denies_the_whole_read_instead_of_a_coverage_gap(
    stage: str,
) -> None:
    h = await authority()
    setattr(h, stage, lambda: setattr(h, "authorization_timeout", True))
    with pytest.raises(TimeoutError, match="authorization transport timeout"):
        await h.collect()
    assert ("child_io" in h.transport_events) == (stage != "before_authorize")


@pytest.mark.parametrize("measure", ["bytes", "events"])
@pytest.mark.parametrize("overflow", [False, True])
async def test_case_limit_includes_all_descendants_across_parent_continue_as_new(
    measure: str, overflow: bool
) -> None:
    h = await authority(generations=2)
    h.include_observation = True
    if measure == "bytes":
        h.child_bytes = 4_194_303 + int(overflow)
    else:
        h.child_events = 4_095 + int(overflow)
    if overflow:
        with pytest.raises(EvaluationNativeUnavailable, match="case_history_bound"):
            await h.collect()
    else:
        result = await h.collect()
        assert len(result.runs) == 2
    assert h.transport_events == ["child_io", "post_io_authorized"] * 2
    assert h.transport_limits == [
        (8_388_608, 8_192),
        (8_388_607, 8_191),
        (8_388_607, 8_191),
        (8_388_607 - h.child_bytes, 8_191 - h.child_events),
    ]
    assert h.transport_stages == [(1, "parent"), (2, "parent"), (1, "children"), (2, "children")]


async def test_all_parents_are_reserved_before_a_large_child_can_consume_case_capacity() -> None:
    h = await authority(generations=2)
    h.parent_changes = {1: parent_violation(), 2: {"history_bytes": 3 * 1024 * 1024}}
    h.include_observation = h.respect_limits = True
    h.child_bytes = 6 * 1024 * 1024
    result = await h.collect()
    assert h.transport_stages == [(1, "parent"), (2, "parent"), (1, "children"), (2, "children")]
    assert len(result.runs) == 2 and result.assessment == "not_scored"
    assert result.runs[0].history_boundary is not None
    assert result.runs[0].history_boundary.violation_codes == ("credential_field_material",)
    assert all(
        run.descendant_histories is not None
        and run.descendant_histories.unverified_codes == ("child_history_bound_or_gap",)
        for run in result.runs
    )
    parent_bytes = [run.history_bytes for run in result.runs]
    assert h.transport_limits == [
        (8_388_608, 8192),
        (8_388_608 - parent_bytes[0], 8191),
        (8_388_608 - parent_bytes[1], 8191),
        (8_388_608 - parent_bytes[0], 8191),
    ]


async def test_no_child_edges_require_no_second_parent_read_or_approval_permission() -> None:
    h = await authority(generations=2)
    h.children_present = False
    h.denied.add(Action.APPROVAL_READ.value)
    result = await h.collect()
    assert len(result.runs) == 2
    assert h.transport_stages == [(1, "parent"), (2, "parent")]
    assert not h.reads and not h.transport_events


async def test_parent_only_transport_cannot_inject_an_unauthorized_child_observation() -> None:
    h = await authority()
    original = h.read_run
    observation = parent_violation()["history_boundary"]

    async def inject(target: EvaluationNativeTarget, **kwargs: Any) -> EvaluationNativeRun:
        assert kwargs["authorize_child"] is None
        snapshot = await original(target, **kwargs)
        descendants = snapshot.descendant_histories
        assert descendants is not None
        child = NativeHistoryDescendantRun(
            namespace=target.namespace,
            workflow_id="unauthorized-software-child",
            run_id="unauthorized-software-child-run",
            parent_workflow_id=target.workflow_id,
            parent_run_id=target.run_id,
            initiated_event_id=1,
            previous_run_id=None,
            status="failed",
            observation=observation,
        )
        return snapshot.model_copy(
            update={
                "descendant_histories": descendants.model_copy(update={"runs": (child,)}),
            }
        )

    h.read_run = inject  # type: ignore[method-assign]
    with pytest.raises(EvaluationNativeUnavailable, match="unauthorized_child_source"):
        await h.collect()
    assert h.transport_stages == [(1, "parent")]
    assert not h.reads and not h.transport_events


@pytest.mark.parametrize(
    "change", ["history_checksum", "first_run_id", "target", "cancel_requested", "history_boundary"]
)
async def test_second_parent_read_cannot_replace_the_previously_bound_parent(change: str) -> None:
    h = await authority()
    if change == "target":
        original = h.source.read_run

        async def initial(target: EvaluationNativeTarget, **_: Any) -> EvaluationNativeRun:
            snapshot = await original(target)
            h.reread_changes["target"] = snapshot.target.model_copy(update={"task_id": uuid4()})
            return snapshot

        h.source.read_run = initial  # type: ignore[method-assign]
    elif change == "history_boundary":
        h.parent_changes = {1: parent_violation()}
        h.reread_changes = {"history_boundary": None}
    else:
        h.reread_changes = {
            change: {
                "history_checksum": "9" * 64,
                "first_run_id": "changed-parent-first-run",
                "cancel_requested": True,
            }[change]
        }
    with pytest.raises(EvaluationNativeUnavailable):
        await h.collect()
    assert h.transport_stages == [(1, "parent"), (1, "children")]


async def test_child_stage_deadline_keeps_original_parent_violation_without_an_extra_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import evaluation_native_sources as source_module

    h = await authority()
    h.parent_changes = {1: parent_violation()}
    ticks = iter((0.0, 21.0))
    monkeypatch.setattr(source_module, "monotonic", lambda: next(ticks, 21.0))
    result = await h.collect()
    assert h.transport_stages == [(1, "parent")]
    assert not h.transport_events and not h.reads
    assert result.runs[0].history_boundary is not None
    assert result.runs[0].history_boundary.violation_codes == ("credential_field_material",)
    assert result.runs[0].descendant_histories is not None
    assert "child_collection_timeout" in result.runs[0].descendant_histories.unverified_codes
