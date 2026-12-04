"""Authorized stop facts fence new use; Temporal still owns actual Schedule execution."""

from datetime import datetime
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_contracts import ScheduleSpecInput
from gridcrew_contracts.formal_schedules import FormalScheduleOccurrenceOrigin
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ScheduleBinding, ScheduleRevision, TemporalDispatchRecord


class SupersededScheduleControl(InvalidMutation):
    """An authorized later stop forbids another send of the original control."""


def stop_references(payload: dict[str, object]) -> tuple[tuple[str, str], ...]:
    if "stop_fence_version" not in payload:
        return ()
    if type(payload["stop_fence_version"]) is not int or payload["stop_fence_version"] != 1:
        raise InvalidMutation("Formal Schedule stop format is unsupported")
    entries = payload.get("superseded_controls")
    if not isinstance(entries, list):
        raise InvalidMutation("Formal Schedule stop has no original control references")
    seen: set[str] = set()
    result = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"command_id", "payload_hash"}:
            raise InvalidMutation("Formal Schedule stop reference is invalid")
        identity, checksum = entry["command_id"], entry["payload_hash"]
        try:
            valid_identity = isinstance(identity, str) and str(UUID(identity)) == identity
        except ValueError:
            valid_identity = False
        if (
            not valid_identity
            or not isinstance(identity, str)
            or identity in seen
            or not isinstance(checksum, str)
            or len(checksum) != 64
            or any(c not in "0123456789abcdef" for c in checksum)
        ):
            raise InvalidMutation("Formal Schedule stop reference has another identity")
        seen.add(identity)
        result.append((identity, checksum))
    return tuple(result)


async def stop_facts(
    session: AsyncSession, binding: ScheduleBinding
) -> tuple[TemporalDispatchRecord, ...]:
    from gridcrew_persistence.schedules import _digest

    rows = (
        await session.scalars(
            select(TemporalDispatchRecord).where(
                TemporalDispatchRecord.tenant_id == binding.tenant_id,
                TemporalDispatchRecord.kind == "schedule_control",
                TemporalDispatchRecord.target_id == binding.id,
                TemporalDispatchRecord.payload["operation"].astext.in_(("pause", "delete")),
            )
        )
    ).all()
    if not rows:
        return ()
    create = await session.scalar(
        select(TemporalDispatchRecord).where(
            TemporalDispatchRecord.tenant_id == binding.tenant_id,
            TemporalDispatchRecord.kind == "schedule_control",
            TemporalDispatchRecord.target_id == binding.id,
            TemporalDispatchRecord.payload["operation"].astext == "create",
        )
    )
    formal = create is not None and create.payload.get("workflow_input_version") == 2
    facts = []
    for row in rows:
        p = row.payload
        if p.get("workflow_input_version") != 2:
            if formal:
                raise InvalidMutation("Formal Schedule stop has another original input version")
            continue
        if (
            row.payload_hash != _digest(p)
            or row.temporal_request_id != str(row.command_id)
            or p.get("tenant_id") != str(binding.tenant_id)
            or p.get("schedule_id") != str(binding.id)
            or p.get("temporal_schedule_id") != binding.temporal_schedule_id
            or p.get("organization_id") != str(binding.organization_id)
            or p.get("workspace_id") != str(binding.workspace_id)
            or p.get("service_principal_id") != str(binding.service_principal_id)
            or create is None
            or p.get("create_payload_hash") != create.payload_hash
        ):
            raise InvalidMutation("Formal Schedule stop has corrupt original scope")
        if any(identity == str(row.command_id) for identity, _ in stop_references(p)):
            raise InvalidMutation("Formal Schedule stop cannot supersede itself")
        facts.append(row)
    return tuple(facts)


async def control_superseded(
    session: AsyncSession, binding: ScheduleBinding, record: TemporalDispatchRecord
) -> bool:
    for stop in await stop_facts(session, binding):
        for identity, checksum in stop_references(stop.payload):
            if identity == str(record.command_id):
                if checksum != record.payload_hash:
                    raise InvalidMutation("Formal Schedule stop original control checksum differs")
                return True
    return False


async def require_occurrence_allowed(
    session: AsyncSession, origin: FormalScheduleOccurrenceOrigin
) -> None:
    binding = await session.scalar(
        select(ScheduleBinding)
        .where(
            ScheduleBinding.tenant_id == origin.tenant_id, ScheduleBinding.id == origin.schedule_id
        )
        .with_for_update()
    )
    if binding is None or binding.status == "deleted":
        raise InvalidMutation("Formal Schedule no longer permits new Task creation")
    facts = await stop_facts(session, binding)
    if any(s.status in {"pending", "leased", "outcome_unknown", "quarantined"} for s in facts):
        raise InvalidMutation("Formal Schedule stop is awaiting native confirmation")
    if origin.trigger_kind == "scheduled" and binding.status != "enabled":
        raise InvalidMutation("Paused Formal Schedule cannot create a new automatic Task")
    if origin.trigger_kind == "scheduled":
        from gridcrew_persistence.schedules import _is_automatic_slot

        revision = await session.get(
            ScheduleRevision, (origin.tenant_id, origin.schedule_id, origin.revision)
        )
        if revision is None or not _is_automatic_slot(
            ScheduleSpecInput.model_validate(revision.spec), origin.scheduled_at
        ):
            raise InvalidMutation("Formal Schedule has no automatic slot for this original time")
    if origin.trigger_kind == "manual":
        try:
            if not origin.occurrence_key.startswith("manual:"):
                raise ValueError("missing manual prefix")
            identity = UUID(origin.occurrence_key.removeprefix("manual:"))
        except ValueError as error:
            raise InvalidMutation(
                "Formal Schedule manual origin has no original command"
            ) from error
        for stop in facts:
            if any(ref == str(identity) for ref, _ in stop_references(stop.payload)):
                raise InvalidMutation("Formal Schedule manual request was superseded by a stop")
    if origin.trigger_kind == "backfill":
        rows = (
            await session.scalars(
                select(TemporalDispatchRecord).where(
                    TemporalDispatchRecord.tenant_id == binding.tenant_id,
                    TemporalDispatchRecord.kind == "schedule_control",
                    TemporalDispatchRecord.target_id == binding.id,
                    TemporalDispatchRecord.payload["operation"].astext == "backfill",
                    TemporalDispatchRecord.status.in_(
                        ("leased", "acknowledged", "outcome_unknown")
                    ),
                )
            )
        ).all()
        allowed = False
        for record in rows:
            p = record.payload
            try:
                matches = p.get("revision") == origin.revision and (
                    datetime.fromisoformat(str(p["start_at"]))
                    <= origin.scheduled_at
                    <= datetime.fromisoformat(str(p["end_at"]))
                )
            except (KeyError, TypeError, ValueError) as error:
                raise InvalidMutation(
                    "Formal Schedule backfill source window is invalid"
                ) from error
            if matches and not await control_superseded(session, binding, record):
                allowed = True
        if not allowed:
            raise InvalidMutation(
                "Formal Schedule backfill request was superseded or is unavailable"
            )
