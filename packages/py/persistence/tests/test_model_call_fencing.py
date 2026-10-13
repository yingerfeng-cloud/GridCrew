"""Local fencing predicate only; database races and provider sends remain unverified."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_persistence.model_call_models import ModelCall, ModelCallAttempt
from gridcrew_persistence.model_calls import ModelAttemptClaim, send_claim_matches


def fixture() -> tuple[ModelCall, ModelCallAttempt, ModelAttemptClaim, datetime]:
    now = datetime(2026, 10, 13, 8, tzinfo=UTC)
    call = ModelCall(
        id=uuid4(),
        tenant_id=uuid4(),
        state="claimed",
        fence=2,
        attempt_count=2,
        deadline=now + timedelta(seconds=60),
    )
    attempt = ModelCallAttempt(
        call_id=call.id,
        tenant_id=call.tenant_id,
        number=2,
        fence=2,
        claim_handle=uuid4(),
        state="claimed",
        lease_until=now + timedelta(seconds=10),
    )
    claim = ModelAttemptClaim(
        call.tenant_id, call.id, 2, 2, attempt.claim_handle, attempt.lease_until
    )
    return call, attempt, claim, now


def test_current_unsent_claim_is_eligible_only_before_lease_expiry() -> None:
    call, attempt, claim, now = fixture()
    assert send_claim_matches(call, attempt, claim, now)
    assert not send_claim_matches(call, attempt, claim, attempt.lease_until)


@pytest.mark.parametrize("change", ["fence", "token", "tenant", "call", "number"])
def test_stale_or_foreign_claim_cannot_send(change: str) -> None:
    call, attempt, claim, now = fixture()
    changed = replace(
        claim,
        **{"fence": 1}
        if change == "fence"
        else {"token": uuid4()}
        if change == "token"
        else {"tenant_id": uuid4()}
        if change == "tenant"
        else {"call_id": uuid4()}
        if change == "call"
        else {"number": 1},
    )
    assert not send_claim_matches(call, attempt, changed, now)


@pytest.mark.parametrize("state", ["sending", "unknown", "received"])
def test_sent_unknown_or_received_state_never_authorizes_another_send(state: str) -> None:
    call, attempt, claim, now = fixture()
    call.state = state
    assert not send_claim_matches(call, attempt, claim, now)
