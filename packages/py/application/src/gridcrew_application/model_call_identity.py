"""Stable model operation identity; no permission, provider or budget authority."""

from datetime import UTC
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_domain.assembly import payload_checksum

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/model-call/v1")


def model_call_key(request: ModelCallInputs | ModelCallRequest) -> str:
    context = request.context
    return "model." + payload_checksum(
        {
            "tenant": str(context.scope.tenant_id),
            "owner_type": context.owner_type,
            "owner_id": str(context.owner_id),
            "release_id": str(context.release.object_id),
            "release_version": context.release.version,
            "release_checksum": context.release.checksum,
            "input_revision": context.input_revision,
            "step": context.logical_step,
            "operation": request.operation,
        }
    )


def model_request_hash(request: ModelCallInputs | ModelCallRequest) -> str:
    body = request.model_dump(mode="json")
    # The reservation is an allocation result, not a new side-effect identity on retries.
    for key in ("call_key", "request_hash", "budget_reservation_id"):
        body.pop(key, None)
    context = dict(body["context"])
    # Continue-As-New and tracing cannot reset a logical call or its attempt budget.
    context.pop("run_generation")
    context.pop("correlation_id")
    body["context"] = context
    body["deadline"] = request.deadline.astimezone(UTC).isoformat()
    return payload_checksum(body)


def model_operation_id(request: ModelCallInputs | ModelCallRequest) -> UUID:
    return uuid5(NAMESPACE, model_call_key(request))
