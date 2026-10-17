"""Conservative provider rejection classification, without billing or retry authority."""

from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_observations import ModelWireContext

# Model Studio's rate-limit and error-code references distinguish these admission
# rejections from quota/billing failures. Unknown codes and server errors stay closed.
_BAILIAN_RATE_CODES = frozenset(
    {
        "Throttling.RateQuota",
        "LimitRequests",
        "limit_requests",
        "Throttling.BurstRate",
        "limit_burst_rate",
    }
)


def is_unaccepted_model_request(context: ModelWireContext, body: bytes) -> bool:
    """Only a complete, timely, known primary rate rejection qualifies for failover.

    This fact does not establish a zero charge. The original reservation stays held.
    No inference is made from error messages, general 429/5xx status, or a timeout.
    """
    if (
        context.send.target.provider_profile != "bailian_cn_chat_v1"
        or context.http_status != 429
        or context.received_at is None
        or context.received_at >= context.request.deadline
        or context.transport_error is not None
        or not isinstance(body, bytes)
    ):
        return False
    try:
        value = decode_json(body, max_bytes=262144, max_depth=8, max_nodes=128)
    except JsonShapeError:
        return False
    if not isinstance(value, dict) or set(value) - {"error", "request_id"}:
        return False
    error = value.get("error")
    if not isinstance(error, dict):
        return False
    code = error.get("code")
    return isinstance(code, str) and code in _BAILIAN_RATE_CODES
