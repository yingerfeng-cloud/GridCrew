"""Declared local counter ports only; these are not the actual providers' tokenizer assets."""

import hashlib
from collections.abc import Callable
from typing import Any

from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounterBinding,
    HistoricalChatCounters,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_contracts.evaluation_inputs import HistoricalChatCounterProfile
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor


class DeclaredHistoricalCounter:
    def __init__(self, template: ModelInputTokenCount, *, bound: int | None = None) -> None:
        self.template = template
        self.bound = template.input_token_upper_bound if bound is None else bound
        self.calls: list[bytes] = []
        self.change: dict[str, Any] = {}
        self.on_count: Callable[[], None] | None = None

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        self.calls.append(messages_json)
        if self.on_count is not None:
            self.on_count()
        return self.template.model_copy(
            update={
                "request_hash": model_request_hash(request),
                "target": target,
                "messages_checksum": hashlib.sha256(messages_json).hexdigest(),
                "input_token_upper_bound": self.bound,
                **self.change,
            }
        )


def counter_inventory(
    template: ModelInputTokenCount,
    counter: DeclaredHistoricalCounter,
) -> HistoricalChatCounters:
    return HistoricalChatCounters(
        (
            HistoricalChatCounterBinding(
                HistoricalChatCounterProfile(
                    target_key=template.target.target_key,
                    model=template.target.model,
                    tokenizer_profile=template.tokenizer_profile,
                    tokenizer_profile_checksum=template.tokenizer_profile_checksum,
                ),
                counter,
            ),
        )
    )
