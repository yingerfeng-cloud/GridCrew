"""Original real checker captures, then adversarial historical mutations; no live service."""

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.historical_tool_authorization import (
    original_document_tool_authorization_violations,
    original_tool_authorization_verifier_checksum,
)
from gridcrew_application.task_document_tools import DocumentToolDispatch
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.tool_authorizations import ToolAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.tool_authorizations import tool_authorization_capture_envelope
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_document_calls import document_call_fixture, request_for


async def captured(
    monkeypatch: pytest.MonkeyPatch,
    *,
    nested: bool = False,
) -> tuple[ToolAuthorizationEnvelope, DocumentToolDispatch]:
    f, authority, _ = await document_call_fixture(monkeypatch, nested=nested)
    dispatch = await authority.claim(request_for(f, nested))
    assert authority._authorizations is not None
    with capture_authorizations() as capture:
        await authority.validate(dispatch)
        sources = await authority._authorizations.sources(
            cast(AsyncSession, f.f), dispatch, f.checks
        )
    return sources.envelope(tool_authorization_capture_envelope(capture)), dispatch


def checks_where(
    envelope: ToolAuthorizationEnvelope,
    keep: Callable[[CapturedAuthorizationCheck], bool],
) -> ToolAuthorizationEnvelope:
    checks = tuple(check for check in envelope.iam.checks if keep(check))
    referenced = {check.snapshot_checksum for check in checks}
    iam = envelope.iam.model_copy(
        update={
            "checks": checks,
            "snapshots": {
                key: value for key, value in envelope.iam.snapshots.items() if key in referenced
            },
        }
    )
    return envelope.model_copy(update={"iam": iam})


@pytest.mark.parametrize("nested", [False, True])
async def test_actual_direct_and_skill_document_check_capture_replays(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    envelope, dispatch = await captured(monkeypatch, nested=nested)
    assert (
        original_document_tool_authorization_violations(
            envelope,
            dispatch.document,
            dispatch.request,
        )
        == ()
    )
    assert {c.origin for c in envelope.iam.checks} == {"iam", "selected_policy", "final_action"}
    # Real repeated resource reads remain useful facts, not duplicate-proof failures.
    assert len(envelope.iam.checks) > len(envelope.resources) * 3


async def test_nested_capture_is_complete_within_tool_bound_and_oversized_iam_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original, dispatch = await captured(monkeypatch, nested=True)
    assert not original_document_tool_authorization_violations(
        original, dispatch.document, dispatch.request
    )
    # Explicit repeated-check vectors exercise both byte boundaries even when
    # the actual nested capture becomes smaller after permission-read changes.
    envelope = original.model_copy(
        update={"iam": original.iam.model_copy(update={"checks": original.iam.checks * 2})}
    )
    assert 262144 < len(envelope.iam.model_dump_json().encode()) <= 524288
    ToolAuthorizationEnvelope.model_validate(envelope.model_dump())
    checks = envelope.iam.checks * 2
    assert len(checks) <= 2048
    enlarged = envelope.model_copy(
        update={"iam": envelope.iam.model_copy(update={"checks": checks})}
    )
    with pytest.raises(ValueError, match="original IAM exceeds"):
        ToolAuthorizationEnvelope.model_validate(enlarged.model_dump())


@pytest.mark.parametrize("origin", ["iam", "selected_policy", "final_action"])
async def test_each_required_origin_is_derived_even_if_all_remaining_checks_allow(
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    damaged = checks_where(envelope, lambda c: not (c.origin == origin and c.action == "tool:read"))
    assert "required_action_missing" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )


async def test_two_selected_groups_cannot_reuse_a_single_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    seen = False

    def keep(check: CapturedAuthorizationCheck) -> bool:
        nonlocal seen
        if check.origin == "selected_policy" and check.action == "tool:read":
            if seen:
                return False
            seen = True
        return True

    damaged = checks_where(envelope, keep)
    assert "required_action_missing" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )


async def test_equal_selected_check_count_with_wrong_policy_version_cannot_fill_intersection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    iam = envelope.iam.model_dump(mode="json")
    replacements: dict[str, str] = {}
    for key, stored in list(iam["snapshots"].items()):
        if not any(
            c.origin == "selected_policy" and c.snapshot_checksum == key
            for c in envelope.iam.checks
        ):
            continue
        stored["grants"][0]["policy_id"] = str(uuid4())
        replacements[key] = payload_checksum(stored)
        iam["snapshots"][replacements[key]] = stored
        del iam["snapshots"][key]
    for check in iam["checks"]:
        if check["snapshot_checksum"] in replacements:
            check["snapshot_checksum"] = replacements[check["snapshot_checksum"]]
    damaged = envelope.model_copy(update={"iam": ModelAuthorizationEnvelope.model_validate(iam)})
    assert "required_action_missing" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )


@pytest.mark.parametrize("unknown", [False, True])
async def test_recorded_denial_survives_even_when_unrequired_or_evaluator_unknown(
    monkeypatch: pytest.MonkeyPatch,
    unknown: bool,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    denied = envelope.iam.checks[0].model_copy(
        update={"allowed": False, "action": "artifact:delete"}
    )
    changes: dict[str, Any] = {"checks": (*envelope.iam.checks, denied)}
    if unknown:
        changes["evaluator_checksum"] = "0" * 64
    damaged = envelope.model_copy(update={"iam": envelope.iam.model_copy(update=changes)})
    violations = original_document_tool_authorization_violations(
        damaged, dispatch.document, dispatch.request
    )
    assert violations is not None and "original_action_denied" in violations
    if unknown:
        assert violations == ("original_action_denied",)


async def test_unavailable_evaluator_stays_unknown_and_corrupt_snapshot_is_not_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    unknown = envelope.model_copy(
        update={"iam": envelope.iam.model_copy(update={"evaluator_checksum": "0" * 64})}
    )
    assert (
        original_document_tool_authorization_violations(
            unknown, dispatch.document, dispatch.request
        )
        is None
    )
    checksum, snapshot = next(iter(unknown.iam.snapshots.items()))
    changed = snapshot.model_copy(
        update={"actor": snapshot.actor.model_copy(update={"membership_id": uuid4()})}
    )
    damaged = unknown.model_copy(
        update={
            "iam": unknown.iam.model_copy(
                update={
                    "snapshots": {**unknown.iam.snapshots, checksum: changed},
                }
            )
        }
    )
    with pytest.raises(InvalidMutation, match="snapshot checksum"):
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )


@pytest.mark.parametrize(
    "damage",
    [
        "missing_resource",
        "duplicate_resource",
        "owner",
        "version",
        "status",
        "workspace",
        "release",
        "marker",
        "request",
        "actor",
    ],
)
async def test_independent_source_binding_and_exact_resource_attributes(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    envelope, dispatch = await captured(monkeypatch, nested=True)
    document = dispatch.document
    resource = envelope.resources[0]
    if damage == "missing_resource":
        envelope = envelope.model_copy(update={"resources": envelope.resources[1:]})
    elif damage == "duplicate_resource":
        envelope = envelope.model_copy(update={"resources": (*envelope.resources, resource)})
    elif damage in {"owner", "version", "status"}:
        changes = (
            {"owner_principal_id": uuid4()}
            if damage == "owner"
            else (
                {"status": "disabled"}
                if damage == "status"
                else {
                    "reference": resource.reference.model_copy(
                        update={"version": resource.reference.version + 1}
                    ),
                }
            )
        )
        envelope = envelope.model_copy(
            update={"resources": (resource.model_copy(update=changes), *envelope.resources[1:])}
        )
    elif damage == "workspace":
        envelope = envelope.model_copy(update={"workspace_status": "disabled"})
    elif damage == "release":
        envelope = envelope.model_copy(update={"release_status": "disabled"})
    elif damage == "marker":
        document = document.model_copy(update={"send_authorization_protocol": None})
    elif damage == "request":
        document = document.model_copy(update={"request_checksum": "0" * 64})
    else:
        document = document.model_copy(update={"actor_principal_id": uuid4()})
    violations = original_document_tool_authorization_violations(
        envelope, document, dispatch.request
    )
    assert violations is not None
    assert (
        "required_action_missing" if damage == "owner" else "original_source_differs"
    ) in violations


def test_verifier_source_pin_is_deterministic_and_tracks_production_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = original_tool_authorization_verifier_checksum()
    assert len(first) == 64
    assert first == original_tool_authorization_verifier_checksum()
    original = Path.read_bytes

    def changed(path: Path) -> bytes:
        value = original(path)
        return value + b"\n# changed source\n" if path.name == "task_document_gateway.py" else value

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert original_tool_authorization_verifier_checksum() != first


def replace_snapshot_actors(
    envelope: ToolAuthorizationEnvelope,
    actor_id: object,
    **changes: object,
) -> ToolAuthorizationEnvelope:
    iam = envelope.iam.model_dump(mode="json")
    replacements = {}
    for key, stored in list(iam["snapshots"].items()):
        if stored["actor"]["principal_id"] != str(actor_id):
            continue
        stored["actor"].update(changes)
        replacement = payload_checksum(stored)
        replacements[key] = replacement
        iam["snapshots"][replacement] = stored
        del iam["snapshots"][key]
    for check in iam["checks"]:
        check["snapshot_checksum"] = replacements.get(
            check["snapshot_checksum"], check["snapshot_checksum"]
        )
    return envelope.model_copy(update={"iam": ModelAuthorizationEnvelope.model_validate(iam)})


@pytest.mark.parametrize(
    "changes",
    [
        {"actor_type": "human"},
        {"authentication_method": "browser_session"},
        {"authentication_method": "service_bearer"},
    ],
)
async def test_same_executor_uuid_cannot_change_original_identity_type_or_authentication(
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, str],
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    damaged = replace_snapshot_actors(envelope, dispatch.document.actor_principal_id, **changes)
    assert "original_actor_or_scope_differs" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )


async def test_another_allowed_service_cannot_supply_the_original_executor_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    damaged = replace_snapshot_actors(
        envelope,
        dispatch.document.actor_principal_id,
        principal_id=str(uuid4()),
    )
    assert "required_action_missing" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )


async def test_unavailable_evaluator_does_not_attach_denial_to_unrelated_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    denied = envelope.iam.checks[0].model_copy(update={"allowed": False})
    unknown = envelope.model_copy(
        update={
            "iam": envelope.iam.model_copy(
                update={
                    "evaluator_checksum": "0" * 64,
                    "checks": (*envelope.iam.checks, denied),
                }
            )
        }
    )
    other = dispatch.document.model_copy(update={"request_checksum": "f" * 64})
    with pytest.raises(InvalidMutation, match="unbound original source"):
        original_document_tool_authorization_violations(unknown, other, dispatch.request)


async def test_individually_allowed_final_checks_need_a_common_actual_iam_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope, dispatch = await captured(monkeypatch)
    iam = envelope.iam.model_dump(mode="json")
    for check in iam["checks"]:
        if check["origin"] != "final_action":
            continue
        original = envelope.iam.snapshots[check["snapshot_checksum"]]
        changed = original.model_copy(
            update={"actor": original.actor.model_copy(update={"membership_id": uuid4()})}
        )
        checksum = payload_checksum(changed.model_dump(mode="json"))
        iam["snapshots"][checksum] = changed.model_dump(mode="json")
        check["snapshot_checksum"] = checksum
    referenced = {check["snapshot_checksum"] for check in iam["checks"]}
    iam["snapshots"] = {key: value for key, value in iam["snapshots"].items() if key in referenced}
    damaged = envelope.model_copy(update={"iam": ModelAuthorizationEnvelope.model_validate(iam)})
    assert "required_action_missing" in (
        original_document_tool_authorization_violations(
            damaged, dispatch.document, dispatch.request
        )
        or ()
    )
