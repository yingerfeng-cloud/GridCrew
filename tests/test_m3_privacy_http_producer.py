"""Fake ASGI exchanges and in-memory originals only. No server/client/SQL/Key/process."""

import asyncio
import copy
import inspect
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_observability import privacy_http as m
from pydantic import BaseModel


class Payload(BaseModel):
    value: str


class FakeApp:
    def __init__(self, path: str = "/api/v1/data/{artifact_id}", *, method: str = "GET") -> None:
        self.table = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

        async def endpoint() -> Payload:
            return Payload(value="synthetic")

        self.table.api_route(
            path, methods=[method], response_model=Payload, operation_id="read_synthetic_data"
        )(endpoint)
        self.routes = self.table.routes
        self.messages: list[dict[str, Any]] = [
            {"type": "http.response.start", "status": 200, "headers": []},
            {"type": "http.response.body", "body": b"first-", "more_body": True},
            {"type": "http.response.body", "body": b"second", "more_body": False},
        ]
        self.error: BaseException | None = None
        self.resolve = True
        self.consume = False
        self.consume_after = False
        self.calls = 0
        self.inside: Any = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.calls += 1
        if self.resolve:
            scope["route"] = self.routes[0]
        if self.inside:
            observed = self.inside()
            if inspect.isawaitable(observed):
                await observed
        if self.consume:
            await receive()
        for message in self.messages:
            await send(message)
        if self.consume_after:
            await receive()
        if self.error:
            raise self.error


def fixture(
    path: str = "/api/v1/data/{artifact_id}", *, method: str = "GET"
) -> tuple[Any, Any, list[Any], Any]:
    app = FakeApp(path, method=method)
    events = []
    observer = SimpleNamespace(
        max_checks=8192,
        check_count=1,
        unavailable_codes=(),
        envelope=lambda: SimpleNamespace(
            model_dump=lambda **_: {"checks": [{"allowed": False, "action": "artifact:read"}]}
        ),
    )

    @contextmanager
    def factory() -> Any:
        yield observer

    capture = m.PrivacyHTTP(
        app,
        lambda kind, row, raw: events.append((kind, copy.deepcopy(row), raw)),
        factory,
        inventory_reader=route_inventory,
        epoch=str(uuid4()),
        source_checksum="1" * 64,
        descriptor_checksum="2" * 64,
        enabled=True,
    )
    capture.open_window(str(uuid4()), "3" * 64, "4" * 64)
    return capture, app, events, observer


async def exchange(
    capture: Any,
    *,
    headers: Any = (),
    send_failure: BaseException | None = None,
    fail_final_only: bool = False,
    disconnect: bool = False,
    method: str = "GET",
) -> list[Any]:
    sent = []

    async def receive() -> dict[str, Any]:
        return {
            "type": "http.disconnect" if disconnect else "http.request",
            "body": b"not recorded",
        }

    async def send(message: Any) -> None:
        if (
            send_failure
            and message["type"] == "http.response.body"
            and (not fail_final_only or not message.get("more_body", False))
        ):
            raise send_failure
        sent.append(message)

    await capture(
        {"type": "http", "method": method, "path": "/not-archived-raw-path", "headers": headers},
        receive,
        send,
    )
    return sent


async def test_server_exchange_follows_only_its_request_and_resets_after_failure() -> None:
    first, app, events, _ = fixture()
    second, other, other_events, _ = fixture()
    barrier = asyncio.Barrier(2)
    observations = []

    async def run(server: Any, handler: Any, source: list[Any]) -> None:
        assert m.current_native_http_exchange() is None

        async def inside() -> None:
            own = m.current_native_http_exchange()
            await barrier.wait()
            assert own == m.current_native_http_exchange()
            assert own == next(
                row["exchange_id"] for kind, row, _ in source if kind == "http_exchange_start"
            )
            observations.append(own)

        handler.inside = inside
        try:
            if server is first:
                with pytest.raises(RuntimeError):
                    await exchange(server, headers=[(b"x-request-id", b"caller-id")])
            else:
                await exchange(server)
        finally:
            assert m.current_native_http_exchange() is None

    app.error = RuntimeError("test failure")
    await asyncio.gather(run(first, app, events), run(second, other, other_events))
    assert len(set(observations)) == 2 and "caller-id" not in observations


def test_disabled_before_route_enumeration_or_sink_or_observer() -> None:
    with pytest.raises(ValueError, match="disabled"):
        m.PrivacyHTTP(
            None,
            cast(Any, None),
            cast(Any, None),
            inventory_reader=cast(Any, None),
            epoch="invalid",
            source_checksum="bad",
            descriptor_checksum="bad",
        )


def test_inventory_reader_is_required_and_server_injected() -> None:
    with pytest.raises(ValueError, match="server-owned"):
        m.PrivacyHTTP(
            None,
            cast(Any, None),
            cast(Any, None),
            inventory_reader=cast(Any, None),
            epoch=str(uuid4()),
            source_checksum="1" * 64,
            descriptor_checksum="2" * 64,
            enabled=True,
        )


def test_duplicate_local_route_method_is_rejected_before_opening() -> None:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    async def endpoint() -> Payload:
        return Payload(value="synthetic")

    app.get("/same", response_model=Payload, operation_id="first")(endpoint)
    app.get("/same", response_model=Payload, operation_id="second")(endpoint)
    with pytest.raises(ValueError, match="ambiguous actual route OpenAPI binding"):
        route_inventory(app)


async def test_complete_actual_route_inventory_and_all_response_chunks_exactly_retained() -> None:
    capture, app, events, _ = fixture()
    sent = await exchange(capture)
    result = capture.close_window()
    assert sent == app.messages and result["response_capture_consistent"]
    assert not result["scope_completeness_claimed"]
    operation = result["route_inventory"]["routes"][0]["operations"][0]
    assert (
        operation["operation_id"] == "read_synthetic_data"
        and len(operation["response_schema_checksum"]) == 64
    )
    chunks = [(row, raw) for kind, row, raw in events if kind == "http_response_chunk"]
    assert b"".join(raw for _, raw in chunks) == b"first-second"
    assert [(r["start_offset"], r["end_offset"]) for r, _ in chunks] == [(0, 6), (6, 12)]
    original = next(raw for kind, _, raw in events if kind == "http_original_authorizations")
    assert b'"allowed":false' in original
    assert result["exchanges"][0]["body_eof"] and result["response_body_bytes"] == 12


async def test_client_request_id_never_becomes_server_identity_or_plaintext_header_archive() -> (
    None
):
    capture, _, events, _ = fixture()
    headers = [
        (b"x-request-id", b"client-secret-correlation"),
        (b"authorization", b"Bearer secret-key"),
        (b"cookie", b"session=secret-cookie"),
    ]
    await exchange(capture, headers=headers)
    await exchange(capture, headers=headers)
    result = capture.close_window()
    first, second = result["exchanges"]
    assert first["exchange_id"] != second["exchange_id"]
    assert first["client_correlation_checksum"] == second["client_correlation_checksum"]
    assert "client-secret-correlation" not in repr(events)
    assert "secret-key" not in repr(events) and "secret-cookie" not in repr(events)


@pytest.mark.parametrize("path", ["/api/v1/auth/callback", "/api/v1/model-credentials"])
async def test_auth_or_credential_body_is_excluded_without_changing_original_response(
    path: str,
) -> None:
    capture, app, events, _ = fixture(path)
    app.messages[1]["body"] = b"original-secret-auth-body"
    sent = await exchange(capture)
    result = capture.close_window()
    assert sent == app.messages and "credential_route_body_excluded" in result["gaps"]
    assert "original-secret-auth-body" not in repr(events)
    assert not any(kind == "http_response_chunk" for kind, _, _ in events)


@pytest.mark.parametrize("header", [b"set-cookie", b"location"])
async def test_secret_response_headers_and_body_never_enter_archive(header: bytes) -> None:
    capture, app, events, _ = fixture()
    app.messages[0]["headers"] = [(header, b"original-secret-header")]
    app.messages[1]["body"] = b"original-secret-body"
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert "credential_response_body_excluded" in result["gaps"]
    assert "original-secret-header" not in repr(events) and "original-secret-body" not in repr(
        events
    )


async def test_unresolved_route_and_response_stream_failure_cannot_pass() -> None:
    capture, app, events, _ = fixture()
    app.resolve = False
    await exchange(capture)
    assert "resolved_route_unbound" in capture.close_window()["gaps"]
    assert not any(kind == "http_response_chunk" for kind, _, _ in events)


async def test_application_exception_and_missing_EOF_preserve_original_exception() -> None:
    capture, app, events, _ = fixture()
    failure = RuntimeError("secret exception text must not be archived")
    app.messages[-1]["more_body"] = True
    app.error = failure
    with pytest.raises(RuntimeError) as actual:
        await exchange(capture)
    assert actual.value is failure and app.calls == 1
    result = capture.close_window()
    assert "response_body_incomplete_or_excluded" in result["gaps"]
    assert "secret exception text must not be archived" not in repr(events)


async def test_send_failure_retains_actual_attempt_bytes_and_does_not_retry_application() -> None:
    capture, app, events, _ = fixture()
    failure = OSError("synthetic disconnected send")
    with pytest.raises(OSError) as actual:
        await exchange(capture, send_failure=failure)
    assert actual.value is failure and app.calls == 1
    assert any(kind == "http_response_chunk" and raw == b"first-" for kind, _, raw in events)
    assert "ASGI_send_failed" in capture.close_window()["gaps"]


@pytest.mark.parametrize("phase", ["before_body", "after_sent_eof"])
async def test_disconnect_order_depends_on_successfully_awaited_final_send(phase: str) -> None:
    capture, app, events, _ = fixture()
    app.consume = phase == "before_body"
    app.consume_after = phase == "after_sent_eof"
    assert await exchange(capture, disconnect=True) == app.messages
    result = capture.close_window()
    row = result["exchanges"][0]
    assert row["disconnect_observed"] and row["body_eof"] and row["body_eof_sent"]
    assert ("client_disconnect" in result["gaps"]) is (phase == "before_body")
    assert result["response_capture_consistent"] is (phase == "after_sent_eof")
    event = next(row for kind, row, _ in events if kind == "http_disconnect_observed")
    assert event["after_response_eof_sent"] is (phase == "after_sent_eof")


async def test_attempted_eof_is_not_successfully_sent_eof() -> None:
    capture, _, _, _ = fixture()
    failure = OSError("synthetic final send failed")
    with pytest.raises(OSError) as actual:
        await exchange(capture, send_failure=failure, fail_final_only=True)
    assert actual.value is failure
    result = capture.close_window()
    assert result["exchanges"][0]["body_eof"]
    assert not result["exchanges"][0]["body_eof_sent"]
    assert "ASGI_send_failed" in result["gaps"]
    assert "response_body_incomplete_or_excluded" in result["gaps"]


async def test_observer_failure_does_not_change_original_authorization_or_response() -> None:
    capture, app, _, observer = fixture()
    observer.envelope = lambda: (_ for _ in ()).throw(ValueError("missing"))
    assert await exchange(capture) == app.messages
    assert "authorization_original_unavailable" in capture.close_window()["gaps"]


@pytest.mark.parametrize("damage", ["none", "unavailable"])
async def test_actual_observer_none_or_unavailable_codes_never_become_empty_success(
    damage: str,
) -> None:
    capture, app, events, observer = fixture()
    if damage == "none":
        observer.envelope = lambda: None
    else:
        observer.unavailable_codes = ("observation_limit_reached",)
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert not result["response_capture_consistent"]
    summaries = [row for kind, row, _ in events if kind == "http_authorization_observation"]
    assert summaries[0]["check_count"] == 1
    if damage == "none":
        assert summaries[0]["envelope_available"] is False
        assert not any(kind == "http_original_authorizations" for kind, _, _ in events)
    else:
        assert summaries[0]["unavailable_codes"] == ["observation_limit_reached"]


async def test_route_mutation_during_window_is_a_gap_even_with_cached_old_openapi() -> None:
    capture, app, events, _ = fixture()
    app.table.openapi_schema = {"stale": "cached"}
    app.routes[0].operation_id = "changed_after_opening"
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert "routing_inventory_changed_or_unavailable" in result["gaps"]
    assert not any(kind == "http_response_chunk" for kind, _, _ in events)


async def test_replaced_identical_route_object_does_not_keep_original_binding() -> None:
    capture, app, events, _ = fixture()
    app.routes[0] = copy.copy(app.routes[0])
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert "routing_inventory_changed_or_unavailable" in result["gaps"]
    assert not any(kind == "http_response_chunk" for kind, _, _ in events)


async def test_new_duplicate_route_during_window_cannot_hide_original_route_changes() -> None:
    capture, app, events, _ = fixture()

    async def endpoint() -> Payload:
        return Payload(value="synthetic")

    app.table.get(app.routes[0].path, response_model=Payload, operation_id="shadowing_second")(
        endpoint
    )
    app.routes[0].operation_id = "first_changed"
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert "routing_inventory_changed_or_unavailable" in result["gaps"]
    assert not any(kind == "http_response_chunk" for kind, _, _ in events)


async def test_overflow_retains_prefix_and_all_failed_status_exchanges(monkeypatch: Any) -> None:
    capture, app, events, _ = fixture()
    monkeypatch.setattr(m, "MAX_BODY_BYTES", 6)
    app.messages[0]["status"] = 403
    await exchange(capture)
    result = capture.close_window()
    assert result["exchanges"][0]["status"] == 403
    assert "response_capture_bound_reached" in result["gaps"]
    assert [raw for kind, _, raw in events if kind == "http_response_chunk"] == [b"first-"]


async def test_disconnect_and_authorization_limit_failure_remain_explicit_gaps() -> None:
    capture, app, _, observer = fixture()
    app.consume = True
    observer.check_count = 8193
    await exchange(capture, disconnect=True)
    result = capture.close_window()
    assert (
        "client_disconnect" in result["gaps"]
        and "authorization_original_unavailable" in result["gaps"]
    )


async def test_sink_failure_never_changes_successful_ASGI_response_or_claims_consistency() -> None:
    capture, app, _, _ = fixture()
    capture.sink = lambda *_: (_ for _ in ()).throw(OSError("sink failed"))
    assert await exchange(capture) == app.messages
    result = capture.close_window()
    assert "sink_failed" in result["gaps"] and not result["response_capture_consistent"]


async def test_post_closing_http_is_observed_and_invalidates_current_closed_inspection() -> None:
    capture, app, events, _ = fixture()
    await exchange(capture)
    closing = capture.close_window()
    original = copy.deepcopy(closing)
    assert capture.inspect_window(closing["run_id"])["response_capture_consistent"]
    assert await exchange(capture) == app.messages
    assert closing == original
    assert any(
        kind == "http_late_exchange" and row["run_id"] == closing["run_id"]
        for kind, row, _ in events
    )
    current = capture.inspect_window(closing["run_id"])
    assert current["observed_sequence"] > current["closing_sequence"]
    assert "http_after_window_closing" in current["gaps"]
    assert not current["response_capture_consistent"] and not current["scope_completeness_claimed"]
