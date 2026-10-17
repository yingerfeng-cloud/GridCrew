"""Exact synthetic review inputs covered by the acceptance egress authorization.

This vocabulary contains no routes, expected decisions or scoring answers. Arbitrary
human/customer comments are deliberately excluded from the current M3 acceptance run.
"""

import hashlib

from gridcrew_application import InvalidMutation

SYNTHETIC_REVIEW_FEEDBACK = (
    "请重新核对合成验收资料的版本和来源。请重新提交方案。",
    "请在合成验收方案中补充来源说明。请重新提交审批。",
)


def review_reason_checksum(reason: str) -> str:
    if not isinstance(reason, str) or not 1 <= len(reason) <= 512:
        raise InvalidMutation("Review requires the actual bounded human command reason")
    return hashlib.sha256(reason.encode("utf-8")).hexdigest()


def approved_review_feedback(reason: str | None, checksum: str) -> str:
    if (
        reason is None
        or reason not in SYNTHETIC_REVIEW_FEEDBACK
        or review_reason_checksum(reason) != checksum
    ):
        raise InvalidMutation("Review feedback is outside approved synthetic acceptance data")
    return reason
