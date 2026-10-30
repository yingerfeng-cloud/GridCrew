"""Real read graphs and codecs, with explicit local SQL/native/blob/count test ports.

This is not provider tokenization, billing, running Workers, or real infrastructure proof.
"""

import importlib
import socket
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_api import runtime as api_runtime
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounters,
    input_recheck_judgments,
)
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_config import Environment, Settings
from gridcrew_contracts.evaluation_models import HistoricalModelInput
from gridcrew_observability import create_noop_observability
from gridcrew_persistence import SqlTaskCommandStore
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_journal_requests import (
    SqlEvaluationJournalRequests,
    SqlEvaluationPriorFaultJournalRequests,
)
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_worker_agent import main as agent
from gridcrew_worker_agent.employee_publication import employee_publication_activities
from gridcrew_worker_agent.evaluation import evaluation_activities
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_input_rechecks import DeclaredHistoricalCounter, counter_inventory
from tests.fixtures.m3_model_sending import prepared_exchange


def settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
        s3_access_key=SecretStr("fixture"),
        s3_secret_key=SecretStr("fixture"),
    )


@pytest.fixture(autouse=True)
def forbid_real_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("composition tests must not connect to a real service")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )


def model_readers(service: EvaluationResultService) -> tuple[SqlEvaluationModelSources, ...]:
    judge = service._adjudications
    contents = judge._contents
    costs = judge._costs
    journals = judge._journals
    assert isinstance(contents, SqlEvaluationContentSources)
    assert isinstance(costs, SqlEvaluationCostSources)
    assert isinstance(journals, EvaluationJournalReconciliationService)
    assert isinstance(journals._requests, SqlEvaluationJournalRequests)
    assert isinstance(journals._prior_faults, SqlEvaluationPriorFaultJournalRequests)
    assert isinstance(journals._prior_faults._reader, PriorFaultObservationService)
    primary = contents._decisions
    journal = journals._requests._contents._decisions
    assert isinstance(primary, SqlEvaluationDecisionSources)
    assert isinstance(journal, SqlEvaluationDecisionSources)
    assert isinstance(primary._models, SqlEvaluationModelSources)
    assert isinstance(journal._models, SqlEvaluationModelSources)
    assert primary._models._prior_fault_inputs is not None
    assert journal._models._prior_fault_inputs is not None
    assert costs._models._prior_fault_inputs is not None
    return primary._models, costs._models, journal._models


@pytest.mark.parametrize("mode", ["absent", "empty", "wrong_profile", "wrong_model", "match"])
async def test_all_three_real_graphs_preserve_exact_inventory_and_unknown_semantics(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Existing fixture exercises actual source capture, normalized receipts, SQL
    # reader and authorization fences with explicit software stores and no HTTP.
    f = await EvaluationModelFixture.create(monkeypatch)
    counter = DeclaredHistoricalCounter(f.counter_template)
    counters = (
        None
        if mode == "absent"
        else HistoricalChatCounters(())
        if mode == "empty"
        else counter_inventory(
            f.counter_template.model_copy(
                update={"tokenizer_profile": "software.different-version.v1"}
            )
            if mode == "wrong_profile"
            else f.counter_template.model_copy(
                update={
                    "target": f.counter_template.target.model_copy(
                        update={"model": f.counter_template.target.model + "-other-version"}
                    )
                }
            )
            if mode == "wrong_model"
            else f.counter_template,
            counter,
        )
    )
    runtime = api_runtime.InfrastructureRuntime(settings(), historical_counters=counters)
    runtime.temporal_client = cast(Client, SimpleNamespace(namespace="composition-only"))
    try:
        evaluation = evaluation_activities(
            runtime.settings, runtime.engine, runtime.temporal_client, counters=counters
        )
        publication = employee_publication_activities(
            runtime.settings, runtime.engine, runtime.temporal_client, counters=counters
        )
        assert isinstance(publication.service.reader, CurrentEvaluationComparisonReader)
        publication_results = publication.service.reader.queries.results
        assert publication_results is not None
        api_results = (await runtime.evaluation_read_queries()).results
        assert api_results is not None
        services = (evaluation.service.results, publication_results, api_results)
        for service in services:
            assert isinstance(service._adjudications._native._approvals, SqlTaskCommandStore)
            assert all(reader._counters is counters for reader in model_readers(service))
        # Construction cannot count, grant live access, or create model observations.
        assert not counter.calls
        before = len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence)
        f.deny_authority = True
        for service in services:
            # Transfer only the actual factory-selected inventory into the existing
            # real reader with software source ports; no substitute count result.
            f.reader._counters = model_readers(service)[0]._counters
            observed = await f.read()
            captured = observed.calls[0].attempts[0].input
            assert isinstance(captured, HistoricalModelInput)
            assert input_recheck_judgments(observed) == (
                "passed" if mode == "match" else "unknown",
                "unknown",
            )
            assert (captured.token_recount is not None) is (mode == "match")
            assert captured.count_verification == (
                "recounted_matches_original" if mode == "match" else "recorded_not_recounted"
            )
        assert counter.calls == ([f.prepared.messages_json] * 3 if mode == "match" else [])
        assert before == (len(f.audit), f.blobs.writes, len(f.receipts), len(f.evidence))
        assert not any(a.endswith(":create") or a.endswith(":operate") for a in f.reads)
    finally:
        await runtime.close()


@pytest.mark.parametrize("provided", [False, True])
async def test_agent_entry_threads_one_inventory_through_both_real_factories(
    monkeypatch: pytest.MonkeyPatch, provided: bool
) -> None:
    prepared, _ = prepared_exchange()
    counter = DeclaredHistoricalCounter(prepared.token_count)
    counters = counter_inventory(prepared.token_count, counter) if provided else None
    config = settings()
    engine = create_async_engine(config.database_url.get_secret_value())
    client = cast(Client, SimpleNamespace(namespace="composition-only"))
    monkeypatch.setattr(agent, "configure_observability", lambda _: create_noop_observability())
    monkeypatch.setattr(agent, "create_database_engine", lambda _, **kw: engine)
    monkeypatch.setattr(agent, "Client", SimpleNamespace(connect=AsyncMock(return_value=client)))
    evaluation = Mock(wraps=evaluation_activities)
    publication = Mock(wraps=employee_publication_activities)
    monkeypatch.setattr(agent, "evaluation_activities", evaluation)
    monkeypatch.setattr(agent, "employee_publication_activities", publication)
    worker = Mock()
    monkeypatch.setattr(agent, "Worker", worker)
    run_owned = AsyncMock()
    monkeypatch.setattr(agent, "run_owned_workers", run_owned)
    # Core startup needs no sending bindings. Read-only assets must not enable cognition.
    await agent.run_worker(config, historical_counters=counters)
    evaluation.assert_called_once_with(config, engine, client, counters=counters)
    publication.assert_called_once_with(config, engine, client, counters=counters)
    assert worker.call_count == 4  # No cognitive poller or sending inventory was created.
    run_owned.assert_awaited_once()
    assert not counter.calls


@pytest.mark.parametrize("provided", [False, True])
async def test_app_lifespan_and_real_runtime_factory_preserve_read_assets_and_ownership(
    monkeypatch: pytest.MonkeyPatch, provided: bool
) -> None:
    app_module = importlib.import_module("gridcrew_api.app")
    counters = HistoricalChatCounters(()) if provided else None
    initialized: list[api_runtime.InfrastructureRuntime] = []
    closed: list[api_runtime.InfrastructureRuntime] = []
    close = api_runtime.InfrastructureRuntime.close

    async def initialize(runtime: api_runtime.InfrastructureRuntime) -> None:
        initialized.append(runtime)
        runtime.temporal_client = cast(Client, SimpleNamespace(namespace="composition-only"))

    async def record_close(runtime: api_runtime.InfrastructureRuntime) -> None:
        closed.append(runtime)
        await close(runtime)

    monkeypatch.setattr(api_runtime.InfrastructureRuntime, "initialize", initialize)
    monkeypatch.setattr(api_runtime.InfrastructureRuntime, "close", record_close)
    app = app_module.create_app(settings(), historical_counters=counters)
    async with app.router.lifespan_context(app):
        runtime = app.state.runtime
        assert isinstance(runtime, api_runtime.InfrastructureRuntime)
        assert initialized == [runtime] and not closed
        assert runtime._historical_counters is counters
        result = (await runtime.evaluation_read_queries()).results
        assert result is not None
        assert all(reader._counters is counters for reader in model_readers(result))
    assert closed == initialized


async def test_override_conflict_is_explicit_and_existing_override_lifecycle_is_preserved() -> None:
    app_module = importlib.import_module("gridcrew_api.app")
    supplied = cast(api_runtime.ApiRuntime, SimpleNamespace(close=AsyncMock()))
    with pytest.raises(ValueError, match="one runtime composition"):
        app_module.create_app(
            settings(), runtime_override=supplied, historical_counters=HistoricalChatCounters(())
        )
    app = app_module.create_app(settings(), runtime_override=supplied)
    async with app.router.lifespan_context(app):
        assert app.state.runtime is supplied
    cast(AsyncMock, supplied.close).assert_not_awaited()


async def test_direct_api_native_reader_installs_the_actual_approval_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = api_runtime.InfrastructureRuntime(settings())
    client = cast(Client, SimpleNamespace(namespace="composition-only"))
    connect = AsyncMock(return_value=client)
    monkeypatch.setattr(api_runtime, "Client", SimpleNamespace(connect=connect))
    try:
        await runtime._connect_temporal()
        assert runtime.temporal_client is client
        assert runtime.evaluation_case_sources is not None
        assert isinstance(runtime.evaluation_case_sources._approvals, SqlTaskCommandStore)
        connect.assert_awaited_once()
    finally:
        await runtime.close()
