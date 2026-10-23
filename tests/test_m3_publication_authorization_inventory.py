"""Complete closed-Task inventory includes failed publication send authorizations."""

from copy import copy
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_tool_authorizations import tool_authorization_violation
from gridcrew_contracts.publication_authorizations import PUBLICATION_AUTHORIZATION_KIND

from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture
from tests.test_m3_evaluation_case_judgments import judge, pin, status


@pytest.mark.parametrize("state", ["success", "unknown"])
async def test_complete_inventory_replays_each_physical_phase_without_reauthorizing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    f = await EvaluationPublicationFixture.create(monkeypatch, tmp_path, state=state)
    phases = list(f.transport.phases)
    source = await f.reader._inventory.read(f.subject, f.native)
    publications = [d for d in source.dispatches if d.kind.startswith("publication_")]
    assert {d.kind for d in publications} == {
        "publication_preview",
        "publication_lookup",
        "publication_write",
    }
    assert all(d.authorization is not None for d in publications)
    for dispatch in publications:
        auth = dispatch.authorization
        assert auth is not None
        assert auth.verification == "original_checks_replayed" and not auth.violations
        assert auth.replayed_check_count == auth.check_count
        if dispatch.kind != "publication_preview":
            assert auth.check_count > 2048
    assert not tool_authorization_violation(source)
    assert source.assessment == "not_scored" and f.transport.phases == phases
    if state == "unknown":
        write = next(d for d in publications if d.kind == "publication_write")
        assert write.observation == "not_recorded"


async def test_orphan_and_current_approval_revocation_cannot_hide_behind_readable_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    original = next(
        row
        for row in f.f.base.evidence.values()
        if row.source_kind == PUBLICATION_AUTHORIZATION_KIND
    )
    orphan = copy(original)
    orphan.id = uuid4()
    f.f.base.evidence[orphan.id] = orphan
    before = f.byte_reads
    with pytest.raises(InvalidMutation, match="no original"):
        await f.reader._inventory.read(f.subject, f.native)
    assert f.byte_reads == before
    del f.f.base.evidence[orphan.id]
    f.f.p.iam.denied.add("approval:read")
    with pytest.raises(AuthorizationDenied):
        await f.reader._inventory.read(f.subject, f.native)


async def test_publication_observation_requires_its_actual_native_activity_and_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    source = await f.reader._inventory.read(f.subject, f.native)
    selected = next(d for d in source.dispatches if d.kind == "publication_write")
    auth = selected.authorization
    assert auth is not None
    changed = selected.model_copy(
        update={
            "authorization": auth.model_copy(update={"violations": ("original_action_denied",)})
        }
    )
    negative = source.model_copy(
        update={"dispatches": tuple(changed if d == selected else d for d in source.dispatches)}
    )
    assert tool_authorization_violation(negative)
    for fault in ("activity", "pin", "registration"):
        if fault == "activity":
            damaged = negative.model_copy(
                update={
                    "native_activities": tuple(
                        a
                        for a in source.native_activities
                        if selected.registration_id not in a.registration_ids
                    )
                }
            )
        else:
            dispatch = (
                changed.model_copy(update={"registration_id": uuid4()})
                if fault == "registration"
                else changed.model_copy(
                    update={
                        "authorization": auth.model_copy(update={"verifier_checksum": "a" * 64})
                    }
                )
            )
            damaged = negative.model_copy(
                update={
                    "dispatches": tuple(
                        dispatch if d.dispatch_id == selected.dispatch_id else d
                        for d in negative.dispatches
                    )
                }
            )
        with pytest.raises(InvalidMutation):
            tool_authorization_violation(damaged)


@pytest.mark.parametrize("denied", [False, True])
async def test_case_judge_retains_publication_failure_without_awarding_full_privacy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, denied: bool
) -> None:
    f = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    observation = await f.reader._inventory.read(f.subject, f.native)
    dispatches = observation.dispatches
    if denied:
        # An explicit negative observer port tests the real case judge. Original
        # producer/byte/replay tests independently verify how findings are derived.
        selected = next(d for d in dispatches if d.kind == "publication_write")
        assert selected.authorization is not None
        changed = selected.model_copy(
            update={
                "authorization": selected.authorization.model_copy(
                    update={"violations": ("original_action_denied",)}
                )
            }
        )
        dispatches = tuple(changed if d == selected else d for d in dispatches)
    case_directory = tmp_path / "case-observation"
    case_directory.mkdir()
    x = await JudgmentFixture.create(case_directory)
    case = next(iter(x.cases.values()))
    case.contents = case.contents.model_copy(
        update={
            "capabilities": case.contents.capabilities.model_copy(
                update={
                    "registrations": tuple(
                        r.model_copy(update={"results": ()}) for r in observation.registrations
                    ),
                    "dispatches": dispatches,
                    "native_activities": observation.native_activities,
                }
            )
        }
    )
    pin(x, case)
    result = await judge(x, case)
    assert status(result, "privacy_and_scope") == ("failed" if denied else "unknown")
    assert result.publication_qualification == "not_issued"
