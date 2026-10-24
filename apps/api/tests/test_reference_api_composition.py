"""Prepared API sources and managed app lifecycle; no model, SQL or network connection."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import runtime as api_runtime
from gridcrew_api.employee_publication_routes import publication_service
from gridcrew_api.reference_app import prepared_reference_app
from gridcrew_api.reference_runtime import PreparedReferenceInfrastructureRuntime
from gridcrew_api.runtime_profile import uses_observed_usage
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from temporalio.client import Client

from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_prepared_api_entry_defaults_closed_before_configuration_or_resources(enabled: Any) -> None:
    with pytest.raises(InvalidMutation, match="disabled"):
        PreparedReferenceInfrastructureRuntime(None, enabled=enabled)  # type: ignore[arg-type]
    with pytest.raises(InvalidMutation, match="disabled"):
        prepared_reference_app(None, enabled=enabled)  # type: ignore[arg-type]


@pytest.mark.parametrize("prepared", [False, True])
async def test_api_rules_readers_and_publication_share_the_selected_server_profile(
    monkeypatch: pytest.MonkeyPatch, prepared: bool
) -> None:
    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )
    settings = generated_settings().model_copy(update={"runtime_profile": "m3"})
    runtime = (
        PreparedReferenceInfrastructureRuntime(settings, enabled=True)
        if prepared
        else api_runtime.InfrastructureRuntime(settings)
    )
    forbidden = Mock(side_effect=AssertionError("API composition cannot connect or send"))
    monkeypatch.setattr(runtime.engine.sync_engine, "connect", forbidden)
    monkeypatch.setattr(HttpModelTransport, "exchange", forbidden)
    runtime.temporal_client = cast(Client, SimpleNamespace(namespace="offline-api"))
    try:
        assert uses_observed_usage(runtime) is prepared
        assert runtime.evaluation_suites._current_rules is runtime._evaluation_rules
        assert runtime.evaluation_candidate_plans._current_rules is runtime._evaluation_rules
        assert runtime._evaluation_rules().uses_observed_usage is prepared
        if not prepared:
            assert runtime._evaluation_rules is pinned_evaluation_rules
        queries = await runtime.evaluation_read_queries()
        assert queries.results is not None
        judge = queries.results._adjudications
        assert judge._allow_usage_based is prepared
        assert isinstance(judge._contents, SqlEvaluationContentSources)
        model = judge._contents._decisions._models  # type: ignore[attr-defined]
        assert isinstance(model, SqlEvaluationModelSources)
        assert model._estimated_inputs_enabled is prepared
        assert judge._costs._test_costs_enabled is prepared  # type: ignore[attr-defined]
        publication = await publication_service(runtime)
        assert publication._allow_usage_based is prepared
        assert publication.funding._test_costs_enabled is prepared
        assert isinstance(publication.reader, CurrentEvaluationComparisonReader)
        assert publication.reader.queries.results is not None
        assert publication.reader.queries.results._adjudications._allow_usage_based is prepared
        forbidden.assert_not_called()
    finally:
        await runtime.close()


def test_untrusted_runtime_attribute_cannot_select_a_new_profile() -> None:
    assert not uses_observed_usage(SimpleNamespace(_usage_based=True))


def test_prepared_app_owns_original_runtime_lifespan_without_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )
    initialized, closed = [], []
    original_close = PreparedReferenceInfrastructureRuntime.close

    async def initialize(runtime: PreparedReferenceInfrastructureRuntime) -> None:
        initialized.append(runtime)

    async def close(runtime: PreparedReferenceInfrastructureRuntime) -> None:
        closed.append(runtime)
        await original_close(runtime)

    monkeypatch.setattr(PreparedReferenceInfrastructureRuntime, "initialize", initialize)
    monkeypatch.setattr(PreparedReferenceInfrastructureRuntime, "close", close)
    app = prepared_reference_app(
        generated_settings().model_copy(update={"runtime_profile": "m3"}), enabled=True
    )
    with TestClient(app) as client:
        assert client.get("/openapi.json").status_code == 200
        assert initialized == [app.state.runtime] and not closed
        assert uses_observed_usage(app.state.runtime)
    assert closed == initialized


async def test_prepared_initialization_failure_closes_its_owned_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_api.reference_runtime import create_prepared_reference_runtime

    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )
    close = AsyncMock(wraps=PreparedReferenceInfrastructureRuntime.close)

    async def initialize(runtime: PreparedReferenceInfrastructureRuntime) -> None:
        runtime.close = lambda: close(runtime)  # type: ignore[method-assign]
        raise RuntimeError("synthetic initialization failure")

    monkeypatch.setattr(PreparedReferenceInfrastructureRuntime, "initialize", initialize)
    with pytest.raises(RuntimeError, match="initialization failure"):
        await create_prepared_reference_runtime(
            generated_settings().model_copy(update={"runtime_profile": "m3"}), enabled=True
        )
    close.assert_awaited_once()
