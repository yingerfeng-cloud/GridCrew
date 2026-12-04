"""Historical prefixes from actual input stores, without live input/export/operate authority."""

from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationService, InvalidMutation
from gridcrew_contracts.evaluation_native import EvaluationNativeActivity, NativeResumeFact
from gridcrew_persistence.historical_model_revisions import HistoricalModelRevisions
from gridcrew_persistence.models import CommandReceipt, InputRequest, InputRevision

from tests.fixtures.m3_historical_revisions import revision_probe


@pytest.mark.parametrize("profile", ["parameter", "handoff", "review"])
async def test_original_prefix_reads_under_current_reader_without_reenacting_human_or_model_actions(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
) -> None:
    p = await revision_probe(monkeypatch, profile)
    reader = HistoricalModelRevisions(AuthorizationService(p.rights, p.rights))
    before = len(getattr(p.fixture, "exports", []))
    facts = await reader.read(p.session, p.subject, p.request, p.native, p.sent_at)
    assert facts.revisions is not None
    payload = facts.revisions.payload(p.request)
    assert isinstance(payload["revisions"], list) and len(payload["revisions"]) == 1
    assert set(p.rights.actions) <= {"task:read", "approval:read"}
    assert len(getattr(p.fixture, "exports", [])) == before
    if profile == "review":
        assert "approval:read" in p.rights.actions


@pytest.mark.parametrize(
    "damage",
    ["native_missing", "native_other", "after_send", "command", "receipt", "scope", "digest"],
)
async def test_changed_original_parameter_prefix_is_not_reconstructed(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    p = await revision_probe(monkeypatch, "parameter")
    f = p.fixture
    if damage.startswith("native"):
        run = p.native.runs[0]
        activities: tuple[EvaluationNativeActivity, ...]
        if damage == "native_missing":
            activities = ()
        else:
            a = run.activities[0]
            fact = a.fact
            assert isinstance(fact, NativeResumeFact)
            changed = fact.request.model_copy(
                update={
                    "revision": fact.request.revision.model_copy(update={"revision_id": uuid4()})
                }
            )
            activities = (
                a.model_copy(update={"fact": fact.model_copy(update={"request": changed})}),
            )
        p.native = p.native.model_copy(
            update={"runs": (run.model_copy(update={"activities": activities}),)}
        )
    elif damage == "after_send":
        f.rows[InputRequest][0].closed_at = p.sent_at + timedelta(seconds=1)
    elif damage == "command":
        from gridcrew_persistence.models import TaskCommand

        f.rows[TaskCommand][0].payload["input_request_checksum"] = "f" * 64
    elif damage == "receipt":
        for r in f.rows[CommandReceipt]:
            if r.phase == "completed":
                r.run_id = "another-native-run"
    elif damage == "scope":
        f.rows[InputRequest][0].tenant_id = uuid4()
    else:
        f.rows[InputRevision][0].input_digest = "f" * 64
    with pytest.raises(InvalidMutation):
        await HistoricalModelRevisions(AuthorizationService(p.rights, p.rights)).read(
            p.session, p.subject, p.request, p.native, p.sent_at
        )


@pytest.mark.parametrize(
    "profile,denied", [("parameter", "task:read"), ("review", "approval:read")]
)
async def test_current_reader_revocation_blocks_private_historical_values(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    denied: str,
) -> None:
    p = await revision_probe(monkeypatch, profile)
    p.rights.denied.add(denied)
    with pytest.raises(AuthorizationDenied):
        await HistoricalModelRevisions(AuthorizationService(p.rights, p.rights)).read(
            p.session, p.subject, p.request, p.native, p.sent_at
        )


async def test_earlier_original_send_does_not_consume_a_later_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await revision_probe(monkeypatch, "parameter")
    reader = HistoricalModelRevisions(AuthorizationService(p.rights, p.rights))
    first = await reader.read(p.session, p.subject, p.request, p.native, p.sent_at)
    later = deepcopy(p.fixture.rows[InputRevision][0])
    later.id, later.round, later.input_digest = uuid4(), 2, "f" * 64
    p.fixture.rows[InputRevision].append(later)
    assert await reader.read(p.session, p.subject, p.request, p.native, p.sent_at) == first
