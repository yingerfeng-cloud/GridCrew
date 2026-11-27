"""Resolve physical I/O to the exact IAM checks already observed in its Temporal Activity."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationEnvelope,
    ObservedAuthorizationInputs,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.evaluation_history_task_starts import persisted_task_start
from gridcrew_application.evaluation_privacy_operations import NativeOperationOwner
from gridcrew_application.platform import InvalidMutation
from gridcrew_application.tasks import task_workflow_id


@dataclass(frozen=True, slots=True)
class ActivityAuthorizationPrefix:
    native_activity_checksum: str
    position: tuple[int, str]
    envelope: ModelAuthorizationEnvelope
    approval_task_id: UUID | None = None
    pending_start_checksum: str | None = None
    final_sequence: int | None = None


def bound_evidence_reader(
    prefix: ActivityAuthorizationPrefix | None,
    start: Mapping[str, Any],
    end: Mapping[str, Any],
    scope: AssetScopeContract,
    evidence_id: UUID,
) -> UUID | None:
    """Resolve the SDK pair's exact IAM check in the independently closed Activity."""
    marker = start.get("private_evidence_read")
    if (
        prefix is None
        or not isinstance(marker, Mapping)
        or marker != end.get("private_evidence_read")
    ):
        return None
    first, last = marker.get("first_check"), marker.get("last_check")
    if (
        set(marker) != {"actor_id", "check_sha256", "first_check", "last_check"}
        or type(first) is not int
        or type(last) is not int
        or not 1 <= first <= last <= len(prefix.envelope.checks)
    ):
        return None
    for check in prefix.envelope.checks[first - 1 : last]:
        actor = prefix.envelope.snapshots[check.snapshot_checksum].actor
        if (
            check.allowed
            and (check.origin, check.action, check.resource_type, check.resource_id)
            == ("iam", "evidence:read", "evidence", evidence_id)
            and (check.tenant_id, check.organization_id, check.workspace_id)
            == (scope.tenant_id, scope.organization_id, scope.workspace_id)
            and (actor.tenant_id, str(actor.principal_id)) == (scope.tenant_id, marker["actor_id"])
            and hashlib.sha256(check.model_dump_json().encode()).hexdigest()
            == marker["check_sha256"]
        ):
            return actor.principal_id
    return None


def native_activity_checksum(
    event: Any, activity: NativeOperationOwner | None = None
) -> str | None:
    fields = _physical_context(event, activity)
    if any(value is None for value in fields.values()) or fields["phase"] != "business":
        return None
    return payload_checksum(
        {"producer": str(event.producer_instance_id), "epoch": str(event.epoch_id), **fields}
    )


def private_read_actor(
    event: Any,
    end: Any,
    prefix: ActivityAuthorizationPrefix | None,
    envelope: ModelAuthorizationEnvelope,
    scope: AssetScopeContract,
    evidence_id: UUID,
    key: str,
    activity_checksum: str | None,
    same_key: Iterable[tuple[UUID, Any]],
    ends: Mapping[UUID, Any],
) -> tuple[UUID | None, UUID | None]:
    """Resolve the original reader or a readback of this Activity's own successful write."""
    from gridcrew_application.historical_tool_authorization import _snapshots

    snapshots = _snapshots(envelope)
    if "private_evidence_read" in event.payload or "private_evidence_read" in end.payload:
        return bound_evidence_reader(prefix, event.payload, end.payload, scope, evidence_id), None

    checks = [
        c
        for c in envelope.checks
        if c.origin == "iam"
        and c.allowed
        and (c.tenant_id, c.organization_id, c.workspace_id)
        == (scope.tenant_id, scope.organization_id, scope.workspace_id)
    ]
    actors = {
        snapshots[c.snapshot_checksum].context.principal_id
        for c in checks
        if (c.action, c.resource_type, c.resource_id) == ("evidence:read", "evidence", evidence_id)
    }
    readback_id = None
    if not actors and activity_checksum is not None:
        writes = []
        for identity, candidate in same_key:
            response = ends.get(identity)
            if (
                candidate.sequence < event.sequence
                and candidate.payload.get("operation") == "put_object"
                and response is not None
                and response.payload.get("outcome") == "response"
                and json.loads(response.payload["response_json"])
                .get("ResponseMetadata", {})
                .get("HTTPStatusCode")
                in {200, 201, 204}
                and json.loads(candidate.payload["request_json"]).get("Key") == key
                and native_activity_checksum(candidate) == activity_checksum
            ):
                writes.append((identity, candidate))
        if writes:
            readback_id = max(writes, key=lambda pair: pair[1].sequence)[0]
            actors = {
                snapshots[c.snapshot_checksum].context.principal_id
                for c in checks
                if c.action == "evidence:create" and c.resource_id is None
            }
    return (next(iter(actors)) if len(actors) == 1 else None), readback_id


def _physical_context(event: Any, activity: NativeOperationOwner | None) -> dict[str, Any]:
    fields = {
        key: event.payload.get(key)
        for key in (
            "task_id",
            "namespace",
            "workflow_id",
            "run_id",
            "activity_id",
            "activity_attempt",
            "phase",
        )
    }
    if activity is not None:
        linked = dict(
            task_id=str(activity.task_id),
            namespace=activity.namespace,
            workflow_id=activity.workflow_id,
            run_id=activity.run_id,
            activity_id=activity.activity_id,
            activity_attempt=activity.attempt,
        )
        if any(fields[k] is not None for k in linked) and any(
            fields[k] != v for k, v in linked.items()
        ):
            raise InvalidMutation("Physical approval read conflicts with its recorded identity")
        fields.update(linked)
    return fields


def _owner(event: Any, native: Mapping[str, Any], *, final: bool) -> tuple[Any, ...]:
    return (
        event.producer_instance_id,
        event.epoch_id,
        native.get("namespace"),
        native.get("workflow_id"),
        native.get("workflow_run_id" if final else "run_id"),
        native.get("activity_id"),
        native.get("attempt" if final else "activity_attempt"),
    )


def _closed_inputs(event: Any) -> ObservedAuthorizationInputs | None:
    p = event.payload
    if (
        event.purpose != "business"
        or p.get("profile") != "gridcrew.private-activity-authorization.v1"
        or p.get("gaps") not in ([], ())
        or p.get("unavailable_codes") not in ([], ())
        or p.get("envelope_available") is not True
    ):
        return None
    if (
        not 0 < len(event.raw) <= 4 * 1024 * 1024
        or type(p.get("envelope_bytes")) is not int
        or p["envelope_bytes"] != len(event.raw)
        or p.get("envelope_checksum") != hashlib.sha256(event.raw).hexdigest()
    ):
        raise InvalidMutation("Final Activity authorization bytes differ from their source")
    source = ObservedAuthorizationInputs.model_validate_json(event.raw)
    native = p.get("native_activity")
    if (
        not isinstance(native, Mapping)
        or type(native.get("attempt")) is not int
        or (
            type(p.get("check_count")) is not int
            or p["check_count"] != len(source.checks)
            or source.egress is not None
        )
    ):
        raise InvalidMutation("Final Activity authorization check inventory differs")
    return source


def _approval_read_owners(
    finals: Sequence[Any],
    starts: Mapping[UUID, Any],
    pending: Sequence[Any],
    tenant: UUID,
    workflows: Mapping[str, str],
    run_id: UUID,
) -> dict[UUID, tuple[NativeOperationOwner, str]]:
    """Join an actual read to one later IAM prefix and the same worker's live SQL start."""
    wanted: dict[tuple[Any, ...], dict[tuple[int, str], list[UUID]]] = defaultdict(dict)
    for identity, event in starts.items():
        p = event.payload
        position = p.get("activity_authorization_position")
        if (
            event.purpose != "business"
            or p.get("phase") != "business"
            or p.get("operation") not in {"get_object", "head_object"}
            or p.get("http_exchange_id")
            or (p.get("task_id") in workflows and workflows[p["task_id"]] == p.get("workflow_id"))
            or not isinstance(position, (list, tuple))
            or len(position) != 2
            or type(position[0]) is not int
            or not 2 <= position[0] <= 8192
            or not isinstance(position[1], str)
            or len(position[1]) != 64
        ):
            continue
        wanted[event.producer_instance_id, event.epoch_id].setdefault(
            (position[0], position[1]), []
        ).append(identity)
    if not wanted:
        return {}
    observed = {}
    for event in pending:
        p = event.payload
        producer = event.producer_instance_id, event.epoch_id
        if (
            producer not in wanted
            or p.get("kind") != "activity"
            or p.get("task_id") not in workflows
        ):
            continue
        if p.get("workflow_id") == workflows[p["task_id"]]:
            continue
        if (
            event.kind != "runtime_native_task_start"
            or event.purpose != "business"
            or p.get("run_id") != str(run_id)
        ):
            raise InvalidMutation("Approval pending start belongs to a different Run")
        original = persisted_task_start(p, event.raw)
        assert original.activity_id is not None
        activity = NativeOperationOwner(
            UUID(p["task_id"]),
            p["workflow_id"],
            p["native_run_id"],
            original.activity_id,
            original.attempt,
            p["namespace"],
        )
        key = (
            *producer,
            activity.namespace,
            activity.workflow_id,
            activity.run_id,
            activity.activity_id,
            activity.attempt,
        )
        if key in observed:
            raise InvalidMutation("Competing original pending starts for an approval Activity")
        observed[key] = activity, original.source_checksum
    result = {}
    for event in finals:
        positions = wanted.get((event.producer_instance_id, event.epoch_id))
        if not positions:
            continue
        p = event.payload
        if (
            event.purpose == "business"
            and p.get("profile") == "gridcrew.private-activity-authorization.v1"
            and type(p.get("check_count")) is int
            and p["check_count"] == 0
            and p.get("envelope_available") is False
            and not event.raw
            and p.get("envelope_bytes") is None
            and p.get("envelope_checksum") is None
            and p.get("unavailable_codes") in ([], ())
            and tuple(p.get("gaps") or ()) == ("activity_authorization_envelope_unavailable",)
        ):
            continue
        source = _closed_inputs(event)
        if source is None:
            raise InvalidMutation(
                "An incomplete Activity prevents unique approval read attribution"
            )
        native = p["native_activity"]
        digest = b""
        limit = max(k[0] for k in positions)
        for count, check in enumerate(source.checks[:limit], 1):
            digest = hashlib.sha256(digest + check.model_dump_json().encode()).digest()
            for identity in positions.get((count, digest.hex()), ()):
                if starts[identity].sequence >= event.sequence:
                    continue
                proof = observed.get(_owner(event, native, final=True))
                if proof is None or identity in result:
                    raise InvalidMutation("Physical approval read has no unique native Activity")
                activity, _ = proof
                executor, human = source.checks[:2]
                if (
                    native.get("activity_type")
                    not in {
                        f"gridcrew.execution.approval.{phase}.v1"
                        for phase in ("begin", "decide", "timeout")
                    }
                    or native.get("task_queue") != "gridcrew.execution.control.v1"
                    or (
                        executor.origin,
                        executor.action,
                        executor.resource_type,
                        executor.resource_id,
                        executor.tenant_id,
                        executor.allowed,
                    )
                    != (
                        "iam",
                        "execution:operate",
                        "workflow_execution",
                        activity.task_id,
                        tenant,
                        True,
                    )
                    or (
                        human.origin,
                        human.action,
                        human.resource_type,
                        human.tenant_id,
                        human.allowed,
                    )
                    != ("iam", "approval:decide", "approval", tenant, True)
                    or human.resource_id is None
                    or (executor.organization_id, executor.workspace_id)
                    != (human.organization_id, human.workspace_id)
                    or activity.workflow_id
                    not in {
                        f"gc-agent-approval-v1-{tenant.hex}-{human.resource_id.hex}-r{r}"
                        for r in range(1, 7)
                    }
                ):
                    raise InvalidMutation(
                        "Approval read differs from its original authorized round"
                    )
                _physical_context(starts[identity], activity)
                result[identity] = proof
    for positions in wanted.values():
        if any(identity not in result for group in positions.values() for identity in group):
            raise InvalidMutation(
                "Physical approval read lacks its original Activity or IAM prefix"
            )
    return result


def activity_authorization_prefixes(
    finals: Sequence[Any],
    starts: Mapping[UUID, Any],
    tenant: UUID,
    tasks: frozenset[UUID],
    *,
    pending_starts: Sequence[Any] = (),
    run_id: UUID | None = None,
) -> dict[UUID, ActivityAuthorizationPrefix]:
    """A closed Activity may supply earlier prefixes only within its own producer epoch."""
    workflows = {str(task): task_workflow_id(tenant, task) for task in tasks}
    approval_reads = (
        _approval_read_owners(finals, starts, pending_starts, tenant, workflows, run_id)
        if run_id is not None
        else {}
    )
    requested: dict[tuple[Any, ...], dict[int, list[tuple[UUID, str, int]]]] = defaultdict(dict)
    for operation_id, event in starts.items():
        p = event.payload
        if (
            "activity_authorization_position" in p
            and p.get("activity_authorization_checksum") is not None
        ):
            raise InvalidMutation("Physical operation has competing authorization sources")
        position = p.get("activity_authorization_position")
        if position is None:
            continue
        approval = approval_reads.get(operation_id)
        context = _physical_context(event, approval[0] if approval else None)
        owner = _owner(event, context, final=False)
        if (
            not isinstance(position, (tuple, list))
            or len(position) != 2
            or type(position[0]) is not int
            or not 1 <= position[0] <= 8192
            or not isinstance(position[1], str)
            or len(position[1]) != 64
            or None in owner
            or type(owner[-1]) is not int
            or owner[-1] < 1
            or any(not isinstance(v, str) or not 1 <= len(v) <= 1024 for v in owner[2:-1])
            or context["task_id"] not in workflows
            or (approval is None and workflows[context["task_id"]] != owner[3])
            or event.purpose != "business"
            or p.get("phase") != "business"
        ):
            raise InvalidMutation("Physical authorization boundary differs from its native Task")
        requested[owner].setdefault(position[0], []).append(
            (operation_id, position[1], event.sequence)
        )

    result: dict[UUID, ActivityAuthorizationPrefix] = {}
    seen = set()
    for event in finals:
        p = event.payload
        native = p.get("native_activity")
        if not isinstance(native, Mapping):
            continue
        owner = _owner(event, native, final=True)
        if owner not in requested:
            continue
        if owner in seen:
            raise InvalidMutation("Competing final observations for one native Activity")
        seen.add(owner)
        source = _closed_inputs(event)
        if source is None:
            continue
        positions = requested[owner]
        if max(positions) > len(source.checks):
            raise InvalidMutation("Physical authorization extends beyond its closed Activity")
        first_operation, _, _ = next(iter(positions.values()))[0]
        approval = approval_reads.get(first_operation)
        activity_checksum = native_activity_checksum(
            starts[first_operation], approval[0] if approval else None
        )
        if activity_checksum is None:
            raise InvalidMutation("Physical authorization has no original Activity")
        digest = b""
        snapshots = {}
        for count, check in enumerate(source.checks, 1):
            digest = hashlib.sha256(digest + check.model_dump_json().encode()).digest()
            snapshots[check.snapshot_checksum] = source.snapshots[check.snapshot_checksum]
            if count not in positions:
                continue
            contract = ModelAuthorizationEnvelope if count <= 2048 else ObservedAuthorizationInputs
            original = contract(
                evaluator_checksum=source.evaluator_checksum,
                snapshots=dict(snapshots),
                checks=source.checks[:count],
            )
            prefix = ActivityAuthorizationPrefix(
                activity_checksum,
                (count, digest.hex()),
                original,
                approval[0].task_id if approval else None,
                approval[1] if approval else None,
                event.sequence,
            )
            for operation_id, recorded, sequence in positions[count]:
                if digest.hex() != recorded or sequence >= event.sequence:
                    raise InvalidMutation("Physical authorization differs from its original prefix")
                result[operation_id] = prefix
    return result


def approval_metadata_tasks(
    finals: Sequence[Any],
    starts: Mapping[UUID, Any],
    prefixes: Mapping[UUID, ActivityAuthorizationPrefix],
    reads: Mapping[UUID, tuple[Any, Any, ModelAuthorizationEnvelope]],
) -> dict[UUID, UUID]:
    """Find the only Activity that could have observed the service read's actual IAM checks.

    Each physical boundary fixes the number of checks already performed. All Activity
    envelopes on the same worker compete, including those with no physical boundaries.
    """
    if not reads:
        return {}
    boundaries: dict[tuple[UUID, UUID, int], list[tuple[int, int]]] = defaultdict(list)
    approval_tasks: dict[tuple[UUID, UUID, int], UUID] = {}
    for identity, proof in prefixes.items():
        if proof.final_sequence is None:
            continue
        event = starts[identity]
        key = event.producer_instance_id, event.epoch_id, proof.final_sequence
        boundaries[key].append((event.sequence, proof.position[0]))
        if proof.approval_task_id is not None:
            approval_tasks[key] = proof.approval_task_id
    candidates: dict[UUID, list[UUID | None]] = defaultdict(list)
    for final in finals:
        producer = final.producer_instance_id, final.epoch_id
        eligible = {
            k: (opened, end, envelope)
            for k, (opened, end, envelope) in reads.items()
            if producer == (end.producer_instance_id, end.epoch_id)
            and end.sequence < final.sequence
        }
        if not eligible:
            continue
        source = _closed_inputs(final)
        # The physical-prefix compiler has already required every envelope on
        # each of these workers to be complete or to contain exactly zero checks.
        if source is None:
            if final.payload.get("check_count") != 0:
                raise InvalidMutation(
                    "Original Activity checks are unavailable for a metadata read"
                )
            continue
        key = (*producer, final.sequence)
        marks = boundaries.get(key, ())
        for identity, (opened, end, envelope) in eligible.items():
            lower = max((count for seq, count in marks if seq < opened.sequence), default=0)
            upper = min(
                (count for seq, count in marks if seq > end.sequence), default=len(source.checks)
            )
            if any(source.snapshots.get(k) != snap for k, snap in envelope.snapshots.items()):
                continue
            remaining = iter(source.checks[lower:upper])
            if all(any(check == actual for actual in remaining) for check in envelope.checks):
                candidates[identity].append(approval_tasks.get(key))
    return {
        identity: matches[0]
        for identity, matches in candidates.items()
        if len(matches) == 1 and matches[0] is not None
    }
