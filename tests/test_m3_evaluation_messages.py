"""Original full sender/capture/decision/message algorithms over explicitly declared ports."""

from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_messages import ModelMessageComposer
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture


@pytest.mark.parametrize(
    "repair,fallback", [(False, False), (True, False), (False, True), (True, True)]
)
async def test_complete_original_messages_are_reconstructed_without_live_send_or_writes(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
    fallback: bool,
) -> None:
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=repair, fallback=fallback
    )
    before = f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts)
    f.deny_authority = True
    result = await f.read_decisions()
    assert result.message_sources is not None
    sources = result.message_sources
    sends = [a for c in result.models.calls for a in c.attempts if a.send_checksum is not None]
    assert len(sources.messages) == len(sends) and sources.messages
    assert all(
        v.verification == "reconstructed_exact" and v.basis_checksum is not None
        for v in sources.messages
    )
    assert len([v for v in sources.messages if v.repair_evidence_id is not None]) == int(repair)
    assert before == (f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts))
    assert sources.full_privacy_and_scope == "not_established"
    assert not any(a.endswith(":operate") or a.endswith(":export") for a in f.reads)
    assert "synthetic-private" not in sources.model_dump_json()


@pytest.mark.parametrize("damage", ["schema", "identity", "revision", "extra"])
async def test_actual_captured_system_or_revision_injection_cannot_match_reconstructed_sources(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, damage=damage)
    result = await f.read_decisions()
    assert result.message_sources is not None
    assert all(v.verification == "differs_original" for v in result.message_sources.messages)
    assert "synthetic-private" not in result.message_sources.model_dump_json()
    assert result.message_sources.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize(
    "action",
    [
        "prompt_template:read",
        "artifact:read",
        "artifact:download",
        "employee_release:read",
        "task:read",
    ],
)
async def test_each_current_read_permission_is_required_even_when_original_send_was_allowed(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    f.denied.add(action)
    before = f.posts, f.blobs.writes
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()
    assert (f.posts, f.blobs.writes) == before


@pytest.mark.parametrize(
    "damage", ["source_scope", "prompt_pin", "source_changed", "prompt_revoked"]
)
async def test_changed_basis_or_read_revocation_during_reconstruction_never_returns_exact(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    ref = f.producer_fixture.d.m.references[0]
    if damage == "source_scope":
        f.original_sources[ref.artifact_id] = replace(
            f.original_sources[ref.artifact_id], workspace_id=uuid4()
        )
    elif damage == "prompt_pin":
        prompt = f.prompt.snapshot.model_copy(
            update={
                "definition": f.prompt.snapshot.definition.model_copy(
                    update={"instructions": "synthetic-private-prompt"}
                )
            }
        )
        f.prompt = replace(
            f.prompt,
            snapshot=prompt,
            checksum=payload_checksum(prompt.model_dump(mode="json")),
        )
    elif damage == "source_changed":

        def change(number: int) -> None:
            if number == 3:
                f.original_sources[ref.artifact_id] = replace(
                    f.original_sources[ref.artifact_id], version=2
                )

        f.source_hook = change
    else:

        def revoke(number: int) -> None:
            if number == 2:
                f.denied.add("prompt_template:read")

        f.prompt_hook = revoke
    with pytest.raises((AuthorizationDenied, InvalidMutation, ValueError)):
        await f.read_decisions()


async def test_missing_compiled_original_output_is_unknown_and_does_not_choose_current_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    f.messages._composer = ModelMessageComposer(())
    result = await f.read_decisions()
    assert result.message_sources is not None
    assert {v.unavailable_reason for v in result.message_sources.messages} == {
        "compiled_output_missing"
    }
    assert all(v.reconstructed_messages_checksum is None for v in result.message_sources.messages)


async def test_original_missing_capture_stays_unknown_without_a_replacement_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    for binding in f.bindings:
        binding.input_evidence_id = None
        binding.input_evidence_checksum = None
        binding.input_payload_checksum = None
    models = await f.reader.read(f.collector, f.native)
    result = await f.messages.read(f.collector, f.native, models, ())
    assert {v.unavailable_reason for v in result.messages} == {"original_input_missing"}


async def test_old_reader_wire_remains_without_message_reconstruction_when_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    f.decision_reader._message_sources = None
    result = await f.read_decisions()
    assert result.message_sources is None and "message_sources" not in result.model_dump()


@pytest.mark.parametrize("damage", ["status", "model", "missing"])
async def test_private_message_envelopes_cannot_relabel_or_omit_an_original_send(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await EvaluationMessageFixture.create_messages(monkeypatch, repair=False)
    result = await f.read_decisions()
    source = result.message_sources
    assert source is not None
    if damage == "status":
        source = source.model_copy(
            update={
                "messages": (
                    source.messages[0].model_copy(update={"verification": "differs_original"}),
                )
            }
        )
    elif damage == "model":
        source = source.model_copy(update={"model_source_checksum": "f" * 64})
    else:
        source = source.model_copy(update={"messages": ()})
    with pytest.raises(ValidationError):
        EvaluationCaseDecisionSources.model_validate(
            result.model_copy(update={"message_sources": source}).model_dump()
        )
