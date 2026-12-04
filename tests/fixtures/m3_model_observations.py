"""Synthetic in-process transport fixtures, never account or provider proof."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_observations import ModelSendSnapshot, ModelWireContext
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition

from tests.fixtures.m3_model_call_inputs import inputs


def wire_fixture() -> tuple[ModelWireContext, bytes]:
    now = datetime.now(UTC)
    data = inputs().model_copy(update={"deadline": now + timedelta(minutes=1)})
    request = ModelCallRequest(
        **data.model_dump(),
        call_key=model_call_key(data),
        request_hash=model_request_hash(data),
        budget_reservation_id=uuid4(),
    )
    target = ModelTargetDescriptor(
        target_key="bailian.cn.flash.20260715",
        provider_profile="bailian_cn_chat_v1",
        model="qwen3.7-flash-2026-07-15",
        base_url="https://synthetic.example.invalid/v1",
        price_version=ModelPolicyDefinition(name="software").primary_price_version,
        credential_ref="env:GRIDCREW_M3_BAILIAN_API_KEY",
        credential_binding_id=uuid4(),
    )
    send = ModelSendSnapshot(
        tenant_id=request.context.scope.tenant_id,
        call_id=uuid4(),
        attempt=1,
        fence=1,
        request_hash=request.request_hash,
        target=target,
        sent_at=now - timedelta(seconds=3),
    )
    context = ModelWireContext(
        request=request,
        send=send,
        observed_at=now - timedelta(seconds=1),
        http_status=200,
        received_at=now - timedelta(seconds=2),
        provider_request_id="software-request-id",
    )
    body = json.dumps(
        {
            "object": "chat.completion",
            "id": "software-completion-id",
            "model": target.model,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "untrusted-private-software-text"},
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 2, "total_tokens": 2},
        },
        separators=(",", ":"),
    ).encode()
    return context, body
