"""Check the original S09 before the owned dispatcher can start the rest of V58."""

import asyncio
import base64
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_history_member_sources import _owners
from gridcrew_application.evaluation_history_task_starts import (
    matched_task_start,
    persisted_task_start,
)
from gridcrew_application.evaluation_history_withdrawals import withdrawal_events
from gridcrew_application.evaluation_privacy_activity_authorizations import (
    activity_authorization_prefixes,
    private_read_actor,
)
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from gridcrew_worker_agent.evaluation_privacy_sealing import iter_native_journal
from temporalio.api.history.v1 import HistoryEvent


@dataclass(frozen=True, slots=True)
class _LiveEvent:
    kind: str
    payload: Mapping[str, Any]
    raw: bytes
    producer_instance_id: UUID
    epoch_id: UUID
    sequence: int | None = None
    purpose: str = "business"


type Journal = tuple[Path, UUID, UUID, str, tuple[tuple[str, Mapping[str, Any], bytes], ...]]


def owned_processes(owner: Any) -> dict[str, dict[str, Any]]:
    from gridcrew_worker_agent.evaluation_privacy_parent import verify_owned_opening

    processes, _ = verify_owned_opening(owner.opening, owner.launch.plan)
    by_id = {p["producer_instance_id"]: p for p in processes}
    if (
        len(by_id) != len(processes)
        or set(by_id) != {r["producer_instance_id"] for r in owner.receipts.values()}
        or len(by_id) != len(owner.receipts)
    ):
        raise InvalidMutation("Every original business process is required")
    by_slot = {}
    for slot, receipt in owner.receipts.items():
        p = by_id[receipt["producer_instance_id"]]
        if (
            receipt["process_opening"]["epoch"] != p["epoch_id"]
            or p["identity"]["pid"] != owner.children[slot].pid
        ):
            raise InvalidMutation("Source process differs from its live registration")
        by_slot[slot] = p
    return by_slot


def live_journals(owner: Any) -> tuple[Journal, ...]:
    processes = owned_processes(owner)
    (task_id,) = (
        a.task_id
        for a in owner.launch.plan.assignments
        if (a.round_number, a.case_id) == (1, "file_verify-S09")
    )
    return tuple(
        (
            owner.launch.output / slot / "business.jsonl",
            UUID(p["producer_instance_id"]),
            UUID(p["epoch_id"]),
            p["role"],
            owner.parents[slot].observed_task_starts(owner.launch.plan.run_id, task_id),
        )
        for slot, p in processes.items()
    )


def _physical(
    journals: tuple[Journal, ...], record: Any, native: Any, owners: Any, evidence: Any
) -> tuple[list[_LiveEvent], int, int]:
    key = evidence.verification_details["object_key"]
    starts, ends, finals, pending = {}, {}, [], []
    workflows = {o.target.workflow_id for o in owners}
    for path, producer, epoch, role, captured in journals:
        clients = set()
        for seq, (kind, p, raw) in enumerate(iter_native_journal(path, live=True), 1):
            if kind == "runtime_native_task_start":
                raise InvalidMutation("S09 worker starts must come from the independent collector")
            if kind == "runtime_native_client":
                clients.add((p["namespace"], p["identity"]))
            elif kind == "activity_authorization":
                finals.append(_LiveEvent(kind, p, raw, producer, epoch, seq))
            elif kind == "object_sdk_start" and json.loads(p["request_json"]).get("Key") == key:
                identity = UUID(p["physical_operation_id"])
                if (
                    identity in starts
                    or p.get("phase") != "business"
                    or p.get("operation") not in {"get_object", "head_object", "put_object"}
                ):
                    raise InvalidMutation(
                        "Unexpected or repeated access to the protected S09 receipt"
                    )
                starts[identity] = _LiveEvent(kind, p, raw, producer, epoch, seq)
            elif kind == "object_sdk_end" and UUID(p["physical_operation_id"]) in starts:
                identity = UUID(p["physical_operation_id"])
                start = starts[identity]
                if (
                    identity in ends
                    or (producer, epoch) != (start.producer_instance_id, start.epoch_id)
                    or start.sequence is None
                    or seq <= start.sequence
                    or p["operation"] != start.payload["operation"]
                    or p.get("activity_authorization_position")
                    != start.payload.get("activity_authorization_position")
                ):
                    raise InvalidMutation("Physical S09 receipt response differs from its request")
                ends[identity] = _LiveEvent(kind, p, raw, producer, epoch, seq)
        for kind, p, raw in captured:
            if (
                kind != "runtime_native_task_start"
                or p.get("run_id") != str(native.run_id)
                or p.get("task_id") != str(native.task_id)
                or p.get("workflow_id") not in workflows
                or role not in {"agent", "tool", "artifact"}
                or (p["kind"] == "workflow" and role != "agent")
                or (p["namespace"], p["worker"]) not in clients
            ):
                raise InvalidMutation(
                    "S09 observed start differs from its original worker and Task"
                )
            pending.append(_LiveEvent(kind, p, raw, producer, epoch))
    if not starts or starts.keys() != ends.keys():
        raise InvalidMutation("S09 protected receipt operations are missing or incomplete")
    scope = record.snapshot.scope
    prefixes = activity_authorization_prefixes(
        finals,
        starts,
        scope.tenant_id,
        frozenset({native.task_id}),
        pending_starts=pending,
        run_id=native.run_id,
    )
    methods, approval_methods, unresolved = [], set(), 0
    for identity, start in starts.items():
        method = start.payload["operation"]
        if method == "put_object":
            continue
        end = ends[identity]
        prefix = prefixes.get(identity)
        if (
            prefix is None
            or end.payload.get("outcome") != "response"
            or json.loads(end.payload["response_json"])
            .get("ResponseMetadata", {})
            .get("HTTPStatusCode")
            != 200
        ):
            raise InvalidMutation(
                "S09 protected receipt read lacks a successful attributed response"
            )
        actor, _ = private_read_actor(
            start,
            end,
            prefix,
            prefix.envelope,
            scope,
            evidence.id,
            key,
            prefix.native_activity_checksum,
            starts.items(),
            ends,
        )
        unresolved += actor is None
        methods.append(method)
        if prefix.approval_task_id == native.task_id:
            approval_methods.add(method)
    if approval_methods != {"head_object", "get_object"}:
        raise InvalidMutation("S09 approval has no complete original protected receipt read")
    return pending, len(methods), unresolved


async def verify_withdrawal_checkpoint(
    runtime: Any, subject: Any, record: Any, journals: tuple[Journal, ...]
) -> dict[str, Any]:
    run_id = record.snapshot.run_id
    results = (await runtime.evaluation_read_queries())._results()
    await results._access.require(subject, record, write=False)
    if subject.principal_id != record.receipt.created_by:
        raise InvalidMutation("The original Run requester must verify S09")
    sources = results._adjudications
    case = "file_verify-S09"
    native = await sources._native.read_case(subject, run_id, 1, case)
    assigned = [a.task_id for a in record.receipt.tasks if (a.round, a.case_id) == (1, case)]
    owners, incomplete = _owners(native)
    if (
        assigned != [native.task_id]
        or native.run_id != run_id
        or native.case_id != case
        or native.round_number != 1
        or len(native.runs) != 1
        or native.runs[0].status != "canceled"
        or incomplete
        or [o.workflow_type for o in owners]
        != ["DigitalEmployeeTaskWorkflow", "HumanApprovalWorkflow"]
    ):
        raise InvalidMutation("S09 needs its registered canceled Task and approval child")
    contents = await sources._contents.read(subject, native)
    calls = contents.capabilities.decisions.models.calls
    if (
        len(calls) != 1
        or len(calls[0].attempts) != 1
        or len(calls[0].attempts[0].observations) != 1
    ):
        raise InvalidMutation("S09 requires one original model send and receipt")
    attempt = calls[0].attempts[0]
    observation = attempt.observations[0]
    # The gateway retains a valid protocol response as pending semantic validation.
    # The approval workflow and its original requester command prove the business decision.
    candidate_reply = (
        observation.outcome == "failed"
        and observation.error is not None
        and observation.error.reason_code == "model.semantic_validation_required"
    )
    if (
        attempt.sent_at is None
        or attempt.state != "received"
        or observation.http_status != 200
        or attempt.target_key != "openai.global.terra61.none.v1"
        or (observation.outcome != "completed" and not candidate_reply)
        or observation.actual_model != "gpt-6.1-terra"
        or not observation.usage.input_tokens
        or not observation.usage.output_tokens
    ):
        raise InvalidMutation("S09 model receipt differs from its OpenAI main send")
    evidence = await results._artifacts.get_evidence(subject, observation.evidence_id)
    scope = record.snapshot.scope
    if (
        (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
        != (scope.tenant_id, scope.organization_id, scope.workspace_id)
        or evidence.checksum != observation.evidence_checksum
        or evidence.source_kind != "model_transport_observation_v1"
    ):
        raise InvalidMutation("S09 protected Evidence differs from its model receipt")
    pending, reads, missing_reads = await asyncio.to_thread(
        _physical, journals, record, native, owners, evidence
    )
    preparations = await sources._preparations.read(subject, native)
    root = native.runs[0]
    starts = missing_starts = 0
    for owner in owners:
        inventory = await sources._history_members._raw.read_members(
            owner.target,
            expected_history_checksum=owner.checksum,
            workflow_type=owner.workflow_type,
        )
        if (
            not inventory.walk_complete
            or inventory.violation_codes
            or inventory.history_checksum != owner.checksum
            or len(inventory.events) != owner.event_count
        ):
            raise InvalidMutation("S09 native history is incomplete")
        events = {
            row.event_id: HistoryEvent.FromString(
                base64.b64decode(row.raw_event_base64, validate=True)
            )
            for row in inventory.events
        }
        if not events[owner.event_count].HasField("workflow_execution_canceled_event_attributes"):
            raise InvalidMutation("S09 Task and approval must both be canceled")
        if owner.target == root.target and (
            len(preparations.withdrawals) != 1
            or root.event_count
            not in withdrawal_events(
                root, inventory, preparations.withdrawals, wire=TemporalHistoryWire()
            )
        ):
            raise InvalidMutation(
                "S09 requester withdrawal differs from the native command and receipts"
            )
        captured = tuple(
            persisted_task_start(e.payload, e.raw)
            for e in pending
            if e.payload["kind"] == "workflow" and e.payload["native_run_id"] == owner.target.run_id
        )
        for event in events.values():
            if event.HasField("workflow_task_started_event_attributes"):
                a = event.workflow_task_started_event_attributes
                starts += 1
                missing_starts += (
                    matched_task_start(event, a.request_id, captured, events[a.scheduled_event_id])
                    is None
                )
    await results._access.require(subject, record, write=False)
    if starts == 0 or missing_starts or missing_reads:
        raise InvalidMutation(
            f"S09 missing original source: {missing_reads}/{reads} receipt read actors, "
            f"{missing_starts}/{starts} workflow starts"
        )
    return {
        "run_id": str(run_id),
        "run_checksum": record.receipt.checksum,
        "task_id": str(native.task_id),
        "evidence_id": str(evidence.id),
        "evidence_checksum": evidence.checksum,
        "history_checksums": [o.checksum for o in owners],
        "receipt_reads": reads,
        "workflow_starts": starts,
    }
