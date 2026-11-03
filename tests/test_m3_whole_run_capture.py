"""Finite complete run capture; synthetic local ports, never acceptance results."""

import json

import pytest
from gridcrew_application.authorization_capture import observe_authorizations, record_authorization
from gridcrew_application.policy import evaluate
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationEnvelope,
    ObservedAuthorizationInputs,
)
from gridcrew_observability.privacy_sealed_host import decode_sealed_http

from tests.test_m3_privacy_http_producer import exchange, fixture
from tests.test_m3_publication_capture_limits import original


async def test_complete_2425_check_observation_survives_producer_and_independent_reader() -> None:
    snapshot, request, attributes = original()
    decision = evaluate(snapshot, request, attributes)
    with observe_authorizations() as observer:
        for _ in range(2425):
            record_authorization(snapshot, request, attributes, decision)
    envelope = observer.envelope()
    assert envelope is not None and len(envelope.checks) == 2425
    raw = envelope.model_dump_json().encode()
    assert 262144 < len(raw) <= 4194304
    assert len(ObservedAuthorizationInputs.model_validate_json(raw).checks) == 2425
    with pytest.raises(ValueError):
        ModelAuthorizationEnvelope.model_validate_json(raw)
    capture, _, records, fake_observer = fixture()
    fake_observer.check_count = observer.check_count
    fake_observer.envelope = observer.envelope
    await exchange(capture)
    assert capture.close_window()["response_capture_consistent"]
    report = decode_sealed_http(records)
    assert not report.unavailable_codes and not report.violations
    stored = next(raw for kind, _, raw in records if kind == "http_original_authorizations")
    assert len(json.loads(stored)["checks"]) == 2425


@pytest.mark.parametrize(
    "damage", ["none", "query", "foreign", "cookie", "redirect", "duplicate", "GET"]
)
async def test_only_exact_owned_run_202_location_keeps_business_body(damage: str) -> None:
    method = "GET" if damage == "GET" else "POST"
    capture, app, records, _ = fixture(
        "/api/v1/employee-releases/{release_id}/evaluation-runs", method=method
    )
    location = f"/api/v1/evaluation-runs/{capture.window['run_id']}".encode()
    if damage == "query":
        location += b"?token=synthetic-secret"
    if damage == "foreign":
        location = b"/api/v1/evaluation-runs/00000000-0000-4000-8000-000000000001"
    headers = [(b"location", location)]
    if damage == "cookie":
        headers.append((b"set-cookie", b"synthetic-secret"))
    if damage == "duplicate":
        headers.append((b"location", location))
    app.messages[0].update(status=302 if damage == "redirect" else 202, headers=headers)
    sent = await exchange(capture, method=method)
    assert sent == app.messages
    capture.close_window()
    archived = b"".join(raw for kind, _, raw in records if kind == "http_response_chunk")
    if damage == "none":
        assert archived == b"first-second"
    else:
        assert not archived
        assert "credential_response_body_excluded" in capture.gaps
    assert b"synthetic-secret" not in b"".join(raw for _, _, raw in records)
