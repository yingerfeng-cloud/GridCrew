"""Prepared common Worker graph, closed CLI and v2 evidence; all external I/O is doubled."""

import ast
import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_input_estimates import PreparedEstimatedModelExchange
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
    estimate_chat_input,
)
from gridcrew_persistence.model_preparation_profiles import (
    SqlVersionedModelCallPreparer,
    SqlVersionedModelSendPreparer,
)
from gridcrew_persistence.model_repairs import SqlModelRepairs
from gridcrew_persistence.model_task_usage_ports import ModelTaskUsageUnavailable
from gridcrew_worker_agent import factory
from gridcrew_worker_agent.reference_cognition import (
    ReferenceCognitiveBindings,
    UnavailableLegacyCounter,
    prepared_reference_cognitive_activities,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_prepared_factory_requires_explicit_mode_before_building_any_assets(enabled: Any) -> None:
    with pytest.raises(InvalidMutation, match="disabled"):
        prepared_reference_cognitive_activities(
            cast(Any, None), cast(Any, None), cast(Any, None), cast(Any, None), enabled=enabled
        )


async def test_prepared_graph_shares_original_authority_journal_usage_proof_and_funding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        old = closed_bindings(f)
        bindings = ReferenceCognitiveBindings(old.collector, old.inventory, old.connector_targets)
        credential = AsyncMock(side_effect=AssertionError("construction must not resolve a key"))
        monkeypatch.setattr(ModelTargetInventory, "resolve_credential", credential)
        graph = prepared_reference_cognitive_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, None),
            bindings,
            enabled=True,
        )
        assert isinstance(graph._preparer, SqlVersionedModelCallPreparer)
        gateway = cast(Any, graph._runtime._models)
        assert isinstance(gateway._sender._preparer, SqlVersionedModelSendPreparer)
        # Funding and sending must pin identical bytes, including governance.
        composer = graph._preparer._estimated._composer
        assert composer is gateway._sender._preparer._estimated._composer
        assert composer is not None
        assert composer._governance_profile == "gridcrew.model.trusted-governance.v18"
        assert (
            graph._preparer._counted._composer._governance_profile
            == gateway._sender._preparer._counted._composer._governance_profile
            == "gridcrew.model.trusted-governance.v2"
        )
        ledger = graph._preparer._counted._ledger
        usage = gateway._store._usage_limits
        assert (
            usage
            is gateway._sender._journal._usage_limits
            is cast(Any, graph._runtime._decisions)._usage_limits
        )
        assert usage._test_costs is ledger._test_costs
        assert usage._observations is gateway._store._observations is gateway._sender._observations
        assert ledger._test_costs._usage is usage._observations._usage
        assert (
            ledger._test_costs._usage._references is gateway._store._authority._targets._references
        )
        assert cast(Any, graph._journal)._authority is gateway._store._authority
        assert gateway._sender._inputs._estimated_inputs_enabled
        assert gateway._sender._transport._estimated_inputs_enabled
        assert isinstance(graph._preparer._counted._counter, UnavailableLegacyCounter)
        credential.assert_not_called()
        assert f.posts == 0 and not f.evidence and not bindings.inventory.calls_enabled
        native_copy = cast(Any, graph._runtime._decisions).with_native(
            SimpleNamespace(verify=AsyncMock())
        )
        assert native_copy._estimated_inputs_enabled and native_copy._usage_limits is usage
        legacy = factory.cognitive_activities(
            generated_settings(), cast(AsyncEngine, None), cast(Client, None), old
        )
        legacy_gateway = cast(Any, legacy._runtime._models)
        assert legacy_gateway._store._usage_limits is None
        assert not legacy_gateway._sender._inputs._estimated_inputs_enabled
        assert not isinstance(legacy._preparer, SqlVersionedModelCallPreparer)
    finally:
        await f.http.aclose()


def test_registered_cli_and_startup_cannot_select_proposed_factory() -> None:
    base = Path(__file__).resolve().parents[1] / "workers/agent/src/gridcrew_worker_agent"
    for file in ("main.py", "startup.py"):
        tree = ast.parse((base / file).read_text())
        assert not any(
            isinstance(n, ast.ImportFrom) and n.module and "reference_cognition" in n.module
            for n in ast.walk(tree)
        )
    assert not any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "prepared_reference_cognitive_activities"
        for n in ast.walk(ast.parse((base / "factory.py").read_text()))
    )


@pytest.mark.parametrize("failure", [None, "disabled", "missing_proof", "usage_unknown", "bytes"])
async def test_v2_decision_requires_exact_original_bytes_and_actual_usage_proof(
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    old = f.prepared
    compact = ModelMessageComposer(
        (CompiledModelOutput(f.d.m.validator.contract, f.d.m.validator.schema_bytes),),
        agent_capabilities=f.d.contracts,
        compact_schema_annotations=True,
    )
    old = replace(
        old, messages_json=compact.compose(old.request, f.d.m.release, f.d.m.prompt, f.d.m.sources)
    )
    estimate = estimate_chat_input(old.request, old.target, old.messages_json)
    cast(Any, f).prepared = PreparedEstimatedModelExchange(
        old.request, old.target, old.messages_json, estimate, old.credential
    )
    f.inputs._estimated_inputs_enabled = True
    f.inputs._estimated_encoder = partial(encode_estimated_chat_payload, enabled=True)
    f.inputs._input_estimator = VisibleChatInputEstimator()
    f.producer._estimated_inputs_enabled = failure != "disabled"
    proof = AsyncMock(
        side_effect=ModelTaskUsageUnavailable("usage unknown")
        if failure == "usage_unknown"
        else None
    )
    f.producer._usage_limits = (
        None if failure == "missing_proof" else cast(Any, SimpleNamespace(verify_candidate=proof))
    )
    # A heuristic may underestimate while actual usage remains inside the approved cap.
    body = json.loads(f.body)
    body["usage"] = {
        "prompt_tokens": estimate.estimated_input_tokens + 1,
        "completion_tokens": 10,
        "total_tokens": estimate.estimated_input_tokens + 11,
    }
    f.body = json.dumps(body).encode()
    receipt = await f.capture_receipt()
    if failure == "bytes":
        source = next(e for e in f.evidence.values() if e.source_kind == "model_input_envelope_v2")
        f.blobs.data[str(source.verification_details["object_key"])] = b"changed"
    if failure is None:
        result = await f.producer.record(old.request, f.call.id, receipt)
        assert result.checked is not None and result.evidence.result == "checked_candidate"
        proof.assert_awaited_once()
        assert f.receipts and f.binding is not None
        repairs = SqlModelRepairs(f.producer, f.inputs, f.authorization, f.collector)
        assert (
            await repairs._messages(cast(AsyncSession, f), old.request, f.claim)
            == old.messages_json
        )
    else:
        with pytest.raises(InvalidMutation):
            await f.producer.record(old.request, f.call.id, receipt)
        assert not any(e.source_kind == "agent_decision_validation_v1" for e in f.evidence.values())
