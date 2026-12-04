"""Actual input/decision readers over explicit SQL, blob and local counter test ports.

No provider tokenizer, model request or real infrastructure is exercised here.
"""

from dataclasses import replace
from typing import cast
from unittest.mock import Mock

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounterBinding,
    HistoricalChatCounters,
)
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_contracts.evaluation_inputs import HistoricalChatCounterProfile
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_persistence import decision_reading
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.decision_reading import decision_reader
from gridcrew_persistence.model_input_evidence import SqlModelInputReader
from gridcrew_persistence.model_preparation import SqlModelCallPreparer
from gridcrew_worker_agent import factory
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_composition import (
    closed_bindings,
    closed_composition,
    closed_read_assets,
)
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory
from tests.fixtures.m3_model_input_store import InputStoreFixture


def _binding(
    template: ModelInputTokenCount, counter: ModelMessageTokenCounter
) -> HistoricalChatCounterBinding:
    return HistoricalChatCounterBinding(
        HistoricalChatCounterProfile(
            target_key=template.target.target_key,
            model=template.target.model,
            tokenizer_profile=template.tokenizer_profile,
            tokenizer_profile_checksum=template.tokenizer_profile_checksum,
        ),
        counter,
    )


def _reader(
    f: InputStoreFixture,
    current: ModelMessageTokenCounter,
    historical: HistoricalChatCounters | None,
) -> SqlModelInputReader:
    return SqlModelInputReader(
        f.authorization,
        f.collector,
        f.blobs,
        encode_chat_payload,
        current,
        environment="test",
        historical_counters=historical,
    )


async def test_reader_uses_original_profile_when_current_and_old_profiles_are_both_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = InputStoreFixture(monkeypatch)
    original = await f.capture()
    old = DeclaredHistoricalCounter(f.prepared.token_count)
    current = DeclaredHistoricalCounter(
        f.prepared.token_count.model_copy(
            update={
                "tokenizer_profile": "software-current-profile",
                "tokenizer_profile_checksum": "e" * 64,
                "input_token_upper_bound": f.prepared.token_count.input_token_upper_bound + 1,
            }
        )
    )
    historical = HistoricalChatCounters(
        (_binding(current.template, current), _binding(old.template, old))
    )
    reader = _reader(f, current, historical)
    before = (dict(f.blobs.data), f.blobs.writes, dict(f.evidence))
    await reader.verify_input(
        cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
    )
    assert (
        await reader.read_messages(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
        == f.prepared.messages_json
    )
    assert old.calls == [f.prepared.messages_json] * 2
    assert current.calls == []
    assert (f.blobs.data, f.blobs.writes, f.evidence) == before


@pytest.mark.parametrize("missing", ["all", "profile", "checksum", "target", "model"])
async def test_missing_exact_original_asset_rejects_without_current_counter_fallback(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    f = InputStoreFixture(monkeypatch)
    original = await f.capture()
    current = Mock(spec=ModelMessageTokenCounter)
    current.count.side_effect = AssertionError("Current counter must not be consulted")
    old = DeclaredHistoricalCounter(f.prepared.token_count)
    entry = _binding(old.template, old)
    changes: dict[str, str] = {
        "profile": "software-other-profile",
        "checksum": "f" * 64,
        "target": (
            "ark.cn.lite.260915"
            if entry.profile.target_key == "bailian.cn.flash.20260715"
            else "bailian.cn.flash.20260715"
        ),
        "model": "software-other-model",
    }
    fields = {
        "profile": "tokenizer_profile",
        "checksum": "tokenizer_profile_checksum",
        "target": "target_key",
        "model": "model",
    }
    historical = HistoricalChatCounters(
        ()
        if missing == "all"
        else (
            replace(
                entry, profile=entry.profile.model_copy(update={fields[missing]: changes[missing]})
            ),
        )
    )
    with pytest.raises(InvalidMutation, match="exact encoding"):
        await _reader(f, current, historical).read_messages(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
    current.count.assert_not_called()
    assert old.calls == []


@pytest.mark.parametrize("fault", ["bound", "profile", "checksum", "framing", "exception"])
async def test_original_asset_recount_must_preserve_every_original_count_fact(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f = InputStoreFixture(monkeypatch)
    original = await f.capture()
    old = DeclaredHistoricalCounter(f.prepared.token_count)
    if fault == "bound":
        old.bound += 1
    elif fault == "exception":

        def fail() -> None:
            raise RuntimeError("private original input must never be echoed")

        old.on_count = fail
    elif fault == "profile":
        old.change = {"tokenizer_profile": "software-wrong-profile"}
    elif fault == "checksum":
        old.change = {"tokenizer_profile_checksum": "f" * 64}
    else:
        old.change = {"includes_chat_framing": False}
    with pytest.raises(InvalidMutation) as error:
        await _reader(f, f, counter_inventory(f.prepared.token_count, old)).verify_input(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
    assert "private original input" not in str(error.value)
    assert old.calls == [f.prepared.messages_json]


@pytest.mark.parametrize("fault", ["iam", "bytes", "evidence"])
async def test_historical_assets_never_replace_current_iam_or_original_bytes_and_evidence(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f = InputStoreFixture(monkeypatch)
    original = await f.capture()
    old = DeclaredHistoricalCounter(f.prepared.token_count)
    if fault == "iam":
        f.grants = ()
    elif fault == "bytes":
        key = next(iter(f.blobs.data))
        f.blobs.data[key] = b"changed original bytes"
    else:
        f.evidence[original.evidence_id].checksum = "f" * 64
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await _reader(f, f, counter_inventory(f.prepared.token_count, old)).read_messages(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
    assert old.calls == []


async def test_legacy_explicit_reader_without_registry_keeps_its_supplied_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = InputStoreFixture(monkeypatch)
    original = await f.capture()
    current = DeclaredHistoricalCounter(f.prepared.token_count)
    assert (
        await _reader(f, current, None).read_messages(
            cast(AsyncSession, f), f.prepared.request, f.claim, f.prepared.target, original
        )
        == f.prepared.messages_json
    )
    assert current.calls == [f.prepared.messages_json]


@pytest.mark.parametrize("fault", ["none", "missing", "late_revocation", "original_bytes"])
async def test_actual_decision_read_graph_uses_original_assets_and_retains_final_read_fences(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        live = closed_composition(monkeypatch, f, cast(Client, None), native_double=True)
        producer = cast(SqlAgentDecisionEvidence, live._runtime._decisions)
        original = await BoundedCognitiveRuntime(f.gateway, producer).run(f.prepared.request)
        assert original.decision is not None
        original_count = f.prepared.token_count
        counter = DeclaredHistoricalCounter(original_count)
        current = Mock(spec=ModelMessageTokenCounter)
        current.count.side_effect = AssertionError("Current counter cannot recheck old input")
        historical = (
            HistoricalChatCounters(())
            if fault == "missing"
            else counter_inventory(original_count, counter)
        )
        source = replace(closed_read_assets(f), counter=current, historical_counters=historical)
        monkeypatch.setattr(decision_reading, "async_sessionmaker", lambda *args, **kw: f)
        monkeypatch.setattr(decision_reading, "SqlTaskModelBudgetAdmission", lambda *args: f)
        checker = producer._checker
        reader = decision_reader(
            source,
            cast(AsyncEngine, None),
            f.authorization,
            checker._registry,
            checker._policies,
            checker._artifacts,
            f.blobs,
            checker._native,
            tuple(checker._contracts.values()),
            checker._deployment,
            environment=producer._environment,
        )
        assert isinstance(reader._inputs, SqlModelInputReader)
        assert reader._inputs._historical_counters is historical
        before = ({key: row.checksum for key, row in f.evidence.items()}, f.blobs.writes)
        if fault == "late_revocation":
            counter.on_count = lambda: setattr(f, "deny_original", True)
        elif fault == "original_bytes":
            row = next(
                row for row in f.evidence.values() if row.source_kind == "model_input_envelope_v1"
            )
            f.blobs.data[str(row.verification_details["object_key"])] = b"changed input"
        if fault == "none":
            actual = await reader.record(
                f.prepared.request,
                original.decision.call_id,
                original.decision.receipt_id,
                expected=original.decision,
            )
            assert actual.evidence == original.decision and actual.checked is not None
            assert counter.calls
        else:
            with pytest.raises((InvalidMutation, AuthorizationDenied)):
                await reader.record(
                    f.prepared.request,
                    original.decision.call_id,
                    original.decision.receipt_id,
                    expected=original.decision,
                )
        current.count.assert_not_called()
        assert f.posts == 1
        assert ({key: row.checksum for key, row in f.evidence.items()}, f.blobs.writes) == before
    finally:
        await f.http.aclose()


async def test_agent_factory_installs_original_assets_only_on_input_revalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        historical = HistoricalChatCounters(())
        bindings = replace(closed_bindings(f), historical_counters=historical)
        graph = factory.cognitive_activities(
            generated_settings(), cast(AsyncEngine, None), cast(Client, None), bindings
        )
        decisions = cast(SqlAgentDecisionEvidence, graph._runtime._decisions)
        assert isinstance(decisions._inputs, SqlModelInputReader)
        assert isinstance(graph._preparer, SqlModelCallPreparer)
        assert decisions._inputs._historical_counters is historical
        assert graph._preparer._counter is bindings.counter
        assert decisions._inputs._counter is bindings.counter
        assert not bindings.inventory.calls_enabled
        assert f.posts == 0 and not f.evidence
    finally:
        await f.http.aclose()
