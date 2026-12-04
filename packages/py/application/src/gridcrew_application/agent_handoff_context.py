"""Exact synthetic handoff context allowed by the current acceptance egress scope."""

import hashlib

from gridcrew_application.platform import InvalidMutation

SYNTHETIC_HANDOFF_CONTEXT = (
    "请依据原有合成资料重新规划，保留原有权限与执行边界。",  # noqa: RUF001
    "请复核原有合成资料后重新规划，需要审批的操作仍需独立批准。",  # noqa: RUF001
)


def approved_handoff_context(value: str) -> str:
    if value not in SYNTHETIC_HANDOFF_CONTEXT:
        raise InvalidMutation("Handoff context is outside the approved synthetic egress scope")
    return value


def handoff_context_checksum(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
