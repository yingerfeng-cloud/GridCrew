"""Only software transport ports and declared credentials; never real proxy/API traffic."""

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any, Final, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import AuthorizationService
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_gateway import ModelGatewaySettings, load_model_gateway_settings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import CalibrationPlan
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.calibration import CalibrationHttpTransport, encode_calibration_payload
from gridcrew_model_gateway.http_transport import (
    HttpModelTransport,
    ModelTransportInputError,
    encode_chat_payload,
    openai_client_request_id,
)
from gridcrew_model_gateway.input_estimates import encode_estimated_chat_payload
from gridcrew_observability.model import ModelTelemetry, observe_model_timeout
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_worker_agent import factory
from gridcrew_worker_agent.model_calibration import calibration_runtime
from gridcrew_worker_agent.reference_cognition import (
    ReferenceCognitiveBindings,
    prepared_reference_cognitive_activities,
)
from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from scripts.m3_calibration_package import reference_selection
from tests.fixtures.m3_calibration import plan as legacy_plan
from tests.fixtures.m3_calibration import send
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_openai_provider import exchange, inventory, openai_calibration_plan, reply

PROXY: Final = "http://127.0.0.1:15236"


class ResponseStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield json.dumps(reply()).encode()


def proxy_inventory() -> ModelTargetInventory:
    old = inventory()
    return ModelTargetInventory(
        old._settings.model_copy(update={"openai_proxy_url": PROXY}), old.tenant_id
    )


def test_proxy_is_explicit_nonsecret_snapshot_configuration_and_default_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ModelGatewaySettings().openai_proxy_url is None
    monkeypatch.setenv("HTTPS_PROXY", "http://external.invalid:15236")
    monkeypatch.setenv("GRIDCREW_M3_OPENAI_PROXY_URL", PROXY)
    settings = load_model_gateway_settings()
    assert settings.openai_proxy_url == PROXY
    assert (
        ModelTargetInventory(settings, uuid4()).openai_proxy_url is None
    )  # Legacy primary stays direct.
    selected = proxy_inventory()
    assert selected.openai_proxy_url == PROXY and not selected.calls_enabled
    assert cast(dict[str, Any], selected._settings.safe_status()["primary"])["proxy_url"] == PROXY
    original = inventory().descriptor_data("openai.global.terra61.v1")
    routed = selected.descriptor_data("openai.global.terra61.v1")
    original.pop("credential_binding_id")
    routed.pop("credential_binding_id")
    assert routed == original  # No target, price, thinking or endpoint definition changes.


@pytest.mark.parametrize(
    "bad",
    [
        "http://example.com:15236",
        "http://127.0.0.1:15237",
        "http://localhost:15236",
        "https://127.0.0.1:15236",
        "socks5://127.0.0.1:15235",
        "http://user:software-secret@127.0.0.1:15236",
        "http://127.0.0.1:15236/",
        "http://127.0.0.1:15236?target=other",
        "http://127.0.0.1:15236\n",
    ],
)
def test_config_and_both_transports_reject_every_other_proxy(bad: str) -> None:
    with pytest.raises(ValidationError) as caught:
        ModelGatewaySettings.model_validate({"openai_proxy_url": bad})
    assert "software-secret" not in str(caught.value)
    for transport in (HttpModelTransport, CalibrationHttpTransport):
        with pytest.raises(
            ModelTransportInputError, match="approved_openai_loopback_http_proxy_required"
        ):
            transport(openai_proxy_url=bad)


@pytest.mark.parametrize(
    "provider,configured,expected",
    [
        ("openai", None, None),
        ("openai", PROXY, PROXY),
        ("bailian", PROXY, None),
        ("ark", PROXY, None),
    ],
)
async def test_formal_transport_routes_only_fixed_openai_and_keeps_tls_retry_guards(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    configured: str | None,
    expected: str | None,
) -> None:
    prepared, snapshot = (
        exchange() if provider == "openai" else prepared_exchange(primary=provider == "bailian")
    )
    constructors: list[dict[str, Any]] = []
    requests: list[httpx.Request] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=ResponseStream())

    def construct(**kwargs: Any) -> httpx.MockTransport:
        constructors.append(kwargs)
        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", construct)
    result = await HttpModelTransport(
        openai_proxy_url=configured,
        estimated_inputs_enabled=provider == "openai",
    ).exchange(prepared, snapshot)
    assert len(requests) == len(constructors) == 1 and result.context.http_status == 200
    assert constructors[0] == {
        "retries": 0,
        "verify": True,
        "trust_env": False,
        **({"proxy": expected} if expected is not None else {}),
    }
    assert str(requests[0].url) == prepared.target.base_url + "/chat/completions"
    assert PROXY.encode() not in requests[0].content
    if provider == "openai":
        expected_body = encode_estimated_chat_payload(
            prepared.request,
            prepared.target,
            prepared.messages_json,
            cast(Any, prepared).estimate,
            enabled=True,
        )
    else:
        expected_body = encode_chat_payload(
            prepared.request,
            prepared.target,
            prepared.messages_json,
            cast(Any, prepared).token_count,
        )
    assert requests[0].content == expected_body
    if provider == "openai":
        body = json.loads(requests[0].content)
        assert requests[0].url.host == "api.openai.com"
        request_id = requests[0].headers["x-client-request-id"]
        assert request_id == openai_client_request_id(snapshot)
        assert len(request_id) == 64 and int(request_id, 16) > 0
        another_attempt = snapshot.model_copy(update={"attempt": snapshot.attempt + 1})
        assert request_id != openai_client_request_id(another_attempt)
        assert body["reasoning_effort"] == "low" and body["store"] is False
        assert body["max_completion_tokens"] == 2000
    else:
        assert "x-client-request-id" not in requests[0].headers


@pytest.mark.parametrize(
    "provider,configured,expected",
    [
        ("openai", None, None),
        ("openai", PROXY, PROXY),
        ("bailian", PROXY, None),
        ("ark", PROXY, None),
    ],
)
async def test_calibration_transport_uses_same_explicit_route_without_provider_drift(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    configured: str | None,
    expected: str | None,
) -> None:
    plan = openai_calibration_plan() if provider == "openai" else legacy_plan()
    snapshot = send(plan, task=1 if provider == "ark" else 0)
    constructors: list[dict[str, Any]] = []
    requests: list[httpx.Request] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=ResponseStream())

    def construct(**kwargs: Any) -> httpx.MockTransport:
        constructors.append(kwargs)
        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", construct)
    wire = await CalibrationHttpTransport(openai_proxy_url=configured).exchange(
        plan,
        snapshot,
        SecretStr("software-credential"),
    )
    assert wire.http_status == 200 and wire.transport_error is None
    assert len(requests) == len(constructors) == 1
    assert constructors[0] == {
        "retries": 0,
        "verify": True,
        "trust_env": False,
        **({"proxy": expected} if expected is not None else {}),
    }
    assert PROXY.encode() not in requests[0].content
    assert requests[0].content == encode_calibration_payload(plan, snapshot.probe)
    if provider == "openai":
        assert requests[0].url.host == "api.openai.com"
        assert json.loads(requests[0].content)["max_completion_tokens"] == 64


@pytest.mark.parametrize(
    "reference,observed", [(False, False), (False, True), (True, False), (True, True)]
)
async def test_default_and_reference_factory_both_pass_the_same_inventory_route(
    monkeypatch: pytest.MonkeyPatch,
    reference: bool,
    observed: bool,
) -> None:
    fixture = CognitiveInvocationFixture(monkeypatch)
    try:
        old = closed_bindings(fixture)
        selected = replace(proxy_inventory(), tenant_id=old.inventory.tenant_id)
        bindings = ReferenceCognitiveBindings(old.collector, selected, old.connector_targets)
        telemetry = cast(ModelTelemetry, object()) if observed else None
        if reference:
            graph = prepared_reference_cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                bindings,
                telemetry=telemetry,
                enabled=True,
            )
        else:
            graph = factory.cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                bindings.controlled(),
                telemetry=telemetry,
            )
        transport = cast(Any, graph._runtime._models)._sender._transport
        if observed:
            transport = transport._transport
        assert transport._openai_proxy_url == PROXY
        assert transport._estimated_inputs_enabled is reference
        assert transport._observer is (observe_model_timeout if observed else None)
        assert fixture.posts == 0 and not fixture.evidence
    finally:
        await fixture.http.aclose()


async def test_calibration_factory_passes_inventory_route_without_any_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = CognitiveInvocationFixture(monkeypatch)
    try:
        selected = proxy_inventory()
        original = openai_calibration_plan()
        plan = CalibrationPlan.model_validate(
            {
                **original.model_dump(),
                "tenant_id": selected.tenant_id,
                "tasks": tuple(
                    t.model_copy(
                        update={
                            "target": ModelTargetDescriptor.model_validate(
                                selected.descriptor_data(t.target.target_key)
                            )
                        }
                    )
                    for t in original.tasks
                ),
            }
        )
        collector = replace(
            closed_bindings(fixture).collector,
            tenant_id=plan.tenant_id,
            principal_id=plan.collector_principal_id,
        )
        executor = replace(collector, principal_id=plan.executor_principal_id)
        runtime = calibration_runtime(
            client=cast(Client, None),
            plan=plan,
            inventory=selected,
            authorization=cast(AuthorizationService, None),
            executor=executor,
            collector=collector,
            sessions=async_sessionmaker(cast(AsyncEngine, None), class_=AsyncSession),
            blobs=cast(ObservationBlobs, None),
            reference_path=reference_selection("openai.global.terra61.v1")[0],
            environment="test",
            switch=CalibrationSwitch(True, plan.run_id, plan.checksum),
        )
        assert runtime.inventory is selected
        assert cast(Any, runtime.activities.sender._transport)._openai_proxy_url == PROXY
        assert fixture.posts == 0 and not fixture.evidence
    finally:
        await fixture.http.aclose()


@pytest.mark.parametrize("reference", [False, True])
async def test_legacy_factory_constructor_receives_no_new_proxy_keyword(
    monkeypatch: pytest.MonkeyPatch,
    reference: bool,
) -> None:
    fixture = CognitiveInvocationFixture(monkeypatch)
    try:
        original = closed_bindings(fixture)
        calls = []

        def legacy_constructor(*, estimated_inputs_enabled: bool = False) -> HttpModelTransport:
            calls.append(estimated_inputs_enabled)
            return HttpModelTransport(estimated_inputs_enabled=estimated_inputs_enabled)

        monkeypatch.setattr(factory, "HttpModelTransport", legacy_constructor)
        if reference:
            prepared_reference_cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                ReferenceCognitiveBindings(
                    original.collector, original.inventory, original.connector_targets
                ),
                enabled=True,
            )
        else:
            factory.cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                original,
            )
        assert calls == [reference] and fixture.posts == 0
    finally:
        await fixture.http.aclose()
