"""Finite graph behavior and telemetry isolation, without a model or native Task."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime, CognitiveRuntimeError
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.cognition import ModelInvocationReference
from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tracers.context import tracing_v2_callback_var
from langsmith.run_helpers import get_tracing_context

from tests.fixtures.m3_agent_decisions import DecisionFixture


class Fixture:
    def __init__(self, state: str = "candidate") -> None:
        self.request = DecisionFixture().m.request
        self.fact = ModelInvocationReference.model_validate(
            {
                "call_id": uuid4(),
                "request_hash": self.request.request_hash,
                "state": state,
                "receipt_id": uuid4() if state in {"candidate", "failed"} else None,
                "reason_code": "software.fact",
            }
        )
        self.decision = AgentDecisionEvidenceReference(
            evidence_id=uuid4(),
            evidence_checksum="a" * 64,
            call_id=self.fact.call_id,
            receipt_id=self.fact.receipt_id or uuid4(),
            identity=decision_identity(self.request),
            result="checked_candidate",
            reason_code="agent.decision.checked_candidate",
        )
        self.models = SimpleNamespace(invoke=AsyncMock(return_value=self.fact))
        self.decisions = SimpleNamespace(validate=AsyncMock(return_value=self.decision))
        self.runtime = BoundedCognitiveRuntime(self.models, self.decisions)


@pytest.mark.parametrize("state", ["candidate", "failed", "unknown", "busy"])
async def test_graph_invokes_once_and_never_treats_non_candidate_as_a_decision(state: str) -> None:
    f = Fixture(state)
    result = await f.runtime.run(f.request)
    assert f.models.invoke.await_count == 1
    assert f.decisions.validate.await_count == (1 if state == "candidate" else 0)
    assert (result.decision is not None) == (state == "candidate")
    assert "goal_summary" not in result.model_dump_json()


@pytest.mark.parametrize(
    "change", ["hash", "context", "release", "revision", "generation", "call", "receipt"]
)
async def test_mismatched_gateway_or_decision_facts_are_rejected(change: str) -> None:
    f = Fixture()
    if change == "hash":
        f.models.invoke.return_value = f.fact.model_copy(update={"request_hash": "f" * 64})
    elif change in {"call", "receipt"}:
        f.decisions.validate.return_value = f.decision.model_copy(update={change + "_id": uuid4()})
    else:
        field = {
            "context": "context_checksum",
            "release": "release_checksum",
            "revision": "input_revision",
            "generation": "run_generation",
        }[change]
        f.decisions.validate.return_value = f.decision.model_copy(
            update={
                "identity": f.decision.identity.model_copy(
                    update={field: 999 if change in {"revision", "generation"} else "f" * 64}
                )
            }
        )
    with pytest.raises(ValueError):
        await f.runtime.run(f.request)


async def test_invalid_decision_evidence_returns_its_failure_without_a_model_repair_loop() -> None:
    f = Fixture()
    f.decisions.validate.return_value = f.decision.model_copy(
        update={"result": "invalid", "reason_code": "agent.invalid"}
    )
    result = await f.runtime.run(f.request)
    assert result.decision is not None and result.decision.result == "invalid"
    assert f.models.invoke.await_count == 1


async def test_expired_request_never_invokes_gateway() -> None:
    from datetime import UTC, datetime, timedelta

    f = Fixture()
    request = f.request.model_copy(update={"deadline": datetime.now(UTC) - timedelta(seconds=1)})
    with pytest.raises(CognitiveRuntimeError, match="deadline"):
        await f.runtime.run(request)
    f.models.invoke.assert_not_awaited()


async def test_inherited_and_environment_tracing_cannot_receive_graph_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = Fixture()
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    token = tracing_v2_callback_var.set(cast(Any, object()))
    config_token = var_child_runnable_config.set({"callbacks": []})

    async def invoke(_: object) -> ModelInvocationReference:
        assert get_tracing_context()["enabled"] is False
        assert tracing_v2_callback_var.get() is None
        return f.fact

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a remote tracer/client must not be constructed")

    monkeypatch.setattr("langchain_core.tracers.langchain.LangChainTracer.__init__", forbidden)
    monkeypatch.setattr("langsmith.Client.__init__", forbidden)
    f.models.invoke.side_effect = invoke
    try:
        await f.runtime.run(f.request)
        assert tracing_v2_callback_var.get() is not None
    finally:
        var_child_runnable_config.reset(config_token)
        tracing_v2_callback_var.reset(token)


@pytest.mark.parametrize("name", ["LANGCHAIN_TRACING", "LANGCHAIN_HANDLER"])
async def test_legacy_telemetry_flags_are_rejected_without_global_mutation(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    f = Fixture()
    monkeypatch.setenv(name, "true")
    with pytest.raises(CognitiveRuntimeError, match="telemetry"):
        await f.runtime.run(f.request)
    f.models.invoke.assert_not_awaited()
