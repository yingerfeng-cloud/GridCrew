"""Stable request identities from structural inputs, not real allocation or supplier proof."""

from datetime import timedelta, timezone
from uuid import UUID, uuid4

from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest

from tests.fixtures.m3_model_call_inputs import inputs


def request(value: ModelCallInputs, reservation: UUID) -> ModelCallRequest:
    return ModelCallRequest(
        **value.model_dump(),
        call_key=model_call_key(value),
        request_hash=model_request_hash(value),
        budget_reservation_id=reservation,
    )


def test_replay_generation_tracing_and_physical_reservation_do_not_create_a_new_call() -> None:
    value = inputs()
    first = request(value, uuid4())
    changed = value.model_copy(
        update={
            "context": value.context.model_copy(
                update={"run_generation": 2, "correlation_id": uuid4()}
            )
        }
    )
    second = request(changed, uuid4())
    assert first.call_key == second.call_key and first.request_hash == second.request_hash
    assert model_operation_id(first) == model_operation_id(second)


def test_changed_input_or_policy_cannot_reuse_the_same_semantic_hash() -> None:
    value = inputs()
    policy = value.model_copy(
        update={"policy": value.policy.model_copy(update={"checksum": "f" * 64})}
    )
    assert model_call_key(policy) == model_call_key(value)
    assert model_request_hash(policy) != model_request_hash(value)
    revision = value.model_copy(
        update={"context": value.context.model_copy(update={"input_revision": 2})}
    )
    assert model_call_key(revision) != model_call_key(value)


def test_deadline_cannot_be_extended_but_equivalent_timezones_have_the_same_hash() -> None:
    value = inputs()
    same = value.model_copy(
        update={"deadline": value.deadline.astimezone(timezone(timedelta(hours=8)))}
    )
    later = value.model_copy(update={"deadline": value.deadline + timedelta(seconds=1)})
    assert model_request_hash(same) == model_request_hash(value)
    assert model_request_hash(later) != model_request_hash(value)
