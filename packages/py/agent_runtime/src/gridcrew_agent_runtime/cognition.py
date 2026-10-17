"""A finite StateGraph over governed ports, without tools, checkpoints or model text."""

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from typing import NotRequired, Protocol, TypedDict

from gridcrew_contracts.agent_decisions import AgentDecisionIdentity
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from langchain_core.globals import get_debug, get_verbose
from langchain_core.tracers.context import run_collector_var, tracing_v2_callback_var
from langgraph.graph import END, START, StateGraph
from langsmith.run_helpers import tracing_context


class CognitiveRuntimeError(ValueError):
    """Stable local reason; no supplier, model or source contents in errors."""


class CognitiveModelGateway(Protocol):
    async def invoke(self, request: ModelCallRequest) -> ModelInvocationReference: ...


class CognitiveDecisionGateway(Protocol):
    async def validate(
        self, request: ModelCallRequest, invocation: ModelInvocationReference
    ) -> AgentDecisionEvidenceReference: ...


class CognitiveRepairGateway(Protocol):
    async def repair(
        self,
        request: ModelCallRequest,
        original: ModelInvocationReference,
        source: AgentDecisionEvidenceReference,
    ) -> ModelInvocationReference | None: ...


class _State(TypedDict):
    request: ModelCallRequest
    invocation: NotRequired[ModelInvocationReference]
    result: NotRequired[CognitiveStepResult]


class BoundedCognitiveRuntime:
    def __init__(
        self,
        models: CognitiveModelGateway,
        decisions: CognitiveDecisionGateway,
        *,
        repairs: CognitiveRepairGateway | None = None,
    ) -> None:
        self._models, self._decisions = models, decisions
        self._repairs = repairs
        graph = StateGraph(_State)
        graph.add_node("model_gateway", self._invoke)
        graph.add_node("decision_gateway", self._validate)
        graph.add_edge(START, "model_gateway")
        graph.add_edge("model_gateway", "decision_gateway")
        graph.add_edge("decision_gateway", END)
        # False also rejects inheritance when this code is called from another graph.
        self._graph = graph.compile(checkpointer=False, store=None, cache=None, debug=False)

    async def _invoke(self, state: _State) -> dict[str, object]:
        request = state["request"]
        result = await self._models.invoke(request)
        result = ModelInvocationReference.model_validate(result.model_dump())
        if result.request_hash != request.request_hash:
            raise CognitiveRuntimeError("cognitive.invocation_mismatch")
        return {"invocation": result}

    async def _validate(self, state: _State) -> dict[str, object]:
        request, invocation = state["request"], state["invocation"]
        decision = None
        if invocation.state == "candidate":
            decision = await self._decisions.validate(request, invocation)
            decision = AgentDecisionEvidenceReference.model_validate(decision.model_dump())
            c = request.context
            expected = AgentDecisionIdentity(
                context_checksum=hashlib.sha256(
                    json.dumps(
                        c.model_dump(mode="json"),
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                ).hexdigest(),
                release_checksum=c.release.checksum,
                input_revision=c.input_revision,
                input_digest=c.input_digest,
                run_generation=c.run_generation,
            )
            if decision.identity != expected:
                raise CognitiveRuntimeError("cognitive.decision_mismatch")
            if (
                invocation.repair_source is not None
                and invocation.repair_source.identity != expected
            ):
                raise CognitiveRuntimeError("cognitive.repair_source_mismatch")
            if (
                self._repairs is not None
                and invocation.repair_source is None
                and decision.result == "invalid"
                and decision.reason_code in STRUCTURAL_REASONS
            ):
                repaired = await self._repairs.repair(request, invocation, decision)
                if repaired is not None:
                    repaired = ModelInvocationReference.model_validate(repaired.model_dump())
                    if (
                        repaired.call_id != invocation.call_id
                        or repaired.request_hash != request.request_hash
                        or repaired.repair_source != decision
                    ):
                        raise CognitiveRuntimeError("cognitive.repair_source_mismatch")
                    invocation = repaired
                    decision = None
                    if invocation.state == "candidate":
                        decision = AgentDecisionEvidenceReference.model_validate(
                            (await self._decisions.validate(request, invocation)).model_dump()
                        )
                        if decision.identity != expected:
                            raise CognitiveRuntimeError("cognitive.decision_mismatch")
        return {"result": CognitiveStepResult(invocation=invocation, decision=decision)}

    async def run(self, request: ModelCallRequest) -> CognitiveStepResult:
        request = ModelCallRequest.model_validate(request.model_dump())
        seconds = min(90.0, (request.deadline - datetime.now(UTC)).total_seconds())
        if seconds <= 0:
            raise CognitiveRuntimeError("cognitive.deadline_expired")
        # Explicitly refuse legacy/global logging instead of mutating another task's settings.
        if (
            get_debug()
            or get_verbose()
            or any(
                os.environ.get(name, "").lower() not in {"", "false", "0"}
                for name in ("LANGCHAIN_TRACING", "LANGCHAIN_HANDLER")
            )
        ):
            raise CognitiveRuntimeError("cognitive.unsafe_telemetry_configuration")
        trace_token = tracing_v2_callback_var.set(None)
        collector_token = run_collector_var.set(None)
        try:
            with tracing_context(enabled=False, parent=False, tags=[], metadata={}, replicas=[]):
                async with asyncio.timeout(seconds):
                    output = await self._graph.ainvoke(
                        {"request": request},
                        config={"callbacks": [], "recursion_limit": 4, "max_concurrency": 1},
                    )
            result = output.get("result")
            if not isinstance(result, CognitiveStepResult):
                raise CognitiveRuntimeError("cognitive.result_missing")
            return result
        finally:
            run_collector_var.reset(collector_token)
            tracing_v2_callback_var.reset(trace_token)
