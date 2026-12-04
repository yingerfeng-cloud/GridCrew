"""Observe the existing single exchange without changing send/receipt or retry decisions."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack

from gridcrew_application.model_sending import ModelTransport
from gridcrew_contracts.model_input_estimates import ModelPreparedInput
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import CapturedModelExchange
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_observability.model import (
    ExchangeOutcome,
    ModelExchangeObservation,
    ModelProvider,
    ModelTelemetry,
)
from gridcrew_observability.runtime import get_logger
from gridcrew_temporal_workflows.activity_observation import uuid_references

logger = get_logger(__name__)


class ObservedModelTransport:
    def __init__(self, transport: ModelTransport, telemetry: ModelTelemetry) -> None:
        self._transport, self._telemetry = transport, telemetry

    def validate(self, prepared: ModelPreparedInput) -> None:
        self._transport.validate(prepared)

    async def exchange(
        self, prepared: ModelPreparedInput, send: ModelSendSnapshot
    ) -> CapturedModelExchange:
        stack = ExitStack()
        observation: ModelExchangeObservation | None = None
        providers: dict[str, ModelProvider] = {
            "bailian_cn_chat_v1": "bailian",
            "ark_cn_chat_v3": "ark",
            "openai_global_chat_v1": "openai",
        }
        provider = providers.get(send.target.provider_profile)
        try:
            if provider is not None:
                try:
                    observation = stack.enter_context(
                        self._telemetry.observe(
                            provider, uuid_references(prepared.request, send), send.attempt
                        )
                    )
                except Exception:
                    logger.warning("model_metric_observation_unavailable")
            try:
                captured = await self._transport.exchange(prepared, send)
            except asyncio.CancelledError:
                if observation is not None:
                    observation.outcome = "cancelled"
                raise
            if observation is not None:
                try:
                    self._result(observation, prepared, send, captured)
                except Exception:
                    logger.warning("model_metric_observation_unavailable")
            return captured
        finally:
            try:
                stack.close()
            except Exception:
                # An unavailable tracer/exporter cannot turn a received exchange
                # into an adapter error, a retry, or a second paid send.
                logger.warning("model_metric_observation_unavailable")

    @staticmethod
    def _result(
        observation: ModelExchangeObservation,
        prepared: ModelPreparedInput,
        send: ModelSendSnapshot,
        captured: CapturedModelExchange,
    ) -> None:
        observation.outcome = "invalid_response"
        if captured.context.request != prepared.request or captured.context.send != send:
            return
        receipt = normalize_transport_receipt(captured.context, captured.body)
        status = captured.context.http_status
        outcome: ExchangeOutcome = (
            "unknown"
            if status is None
            else "rate_limited"
            if status == 429
            else "http_error"
            if not 200 <= status < 300
            else "received"
            if receipt.error and receipt.error.reason_code == "model.semantic_validation_required"
            else "invalid_response"
        )
        usage, cost = receipt.usage, receipt.cost
        observation.result(
            outcome,
            {
                "input": usage.input_tokens,
                "output": usage.output_tokens,
                "cached_input": usage.cached_input_tokens,
                "reasoning_output": usage.reasoning_output_tokens,
            },
            cost_status=cost.status,
            currency=cost.currency,
            amount=cost.actual_amount if cost.status == "actual" else cost.estimated_amount,
        )
