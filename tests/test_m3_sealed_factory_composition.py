"""Concrete constructors and entry lifecycle; all I/O/polling are forbidden ports.

These prove composition/order, not database facts, sealed sources, or a live Run.
"""

import os
import socket
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_api import evaluation_reads as api_reads
from gridcrew_api import runtime as api_runtime
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_privacy_runtime_openings import ProtectedRuntimeOpenings
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    SealedRuntimeSourceReader,
)
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.evaluation_privacy_runtime_openings import SqlRuntimeOpeningIndex
from gridcrew_worker_agent import evaluation_adjudications as worker_sources
from gridcrew_worker_agent import evaluation_only as host
from gridcrew_worker_agent import evaluation_sources as worker_contents
from opentelemetry import metrics, trace
from pydantic import SecretStr
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from workers.agent.tests.test_evaluation_only import collector as software_collector
from workers.agent.tests.test_evaluation_only import prepared


class NoIOBlobs:
    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("Source construction must not access object storage: " + name)


class ProviderReadForbidden(dict[str, str]):
    def __getitem__(self, key: str) -> str:
        if key in {"OPENAI_API_KEY", "GRIDCREW_M3_BAILIAN_API_KEY", "GRIDCREW_M3_ARK_API_KEY"}:
            raise AssertionError("Historical source construction read a provider credential")
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self:
            return self[key]
        return default


@pytest.fixture
async def composition(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    settings = Settings(
        runtime_profile="m3",
        database_url=SecretStr("postgresql+asyncpg://offline:offline@127.0.0.1:1/no_io"),
        s3_access_key=SecretStr("synthetic-access"),
        s3_secret_key=SecretStr("synthetic-secret"),
    )
    engine = create_async_engine(settings.database_url.get_secret_value())

    @event.listens_for(engine.sync_engine, "do_connect")
    def no_database(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Composition must not connect to SQL")

    def no_socket(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Composition must not connect to the network")

    monkeypatch.setattr(socket.socket, "connect", no_socket)
    monkeypatch.setattr(os, "environ", ProviderReadForbidden(os.environ))
    for module in (api_runtime, worker_contents):
        monkeypatch.setattr(module, "S3ObjectStore", NoIOBlobs)
    observation = SimpleNamespace(
        tracer=trace.get_tracer("factory-software"),
        meter=metrics.get_meter("factory-software"),
        shutdown=Mock(),
    )
    monkeypatch.setattr(api_runtime, "configure_observability", lambda _: observation)
    monkeypatch.setattr(api_runtime, "create_database_engine", lambda _: engine)
    connect = AsyncMock(side_effect=AssertionError("Factory opened an extra Temporal client"))
    monkeypatch.setattr(Client, "connect", connect)
    runtime = api_runtime.InfrastructureRuntime(settings)
    try:
        yield SimpleNamespace(
            settings=settings,
            engine=engine,
            runtime=runtime,
            client=SimpleNamespace(namespace=settings.temporal_namespace),
            connect=connect,
        )
    finally:
        await engine.dispose()


def require_graph(service: Any) -> None:
    assert service._privacy is not None
    sources = service._privacy._sources
    assert isinstance(sources, SealedPrivacySupplementReader)
    assert sources._queries is service._native._queries
    assert sources._native is service._native
    assert sources._contents is service._contents
    assert isinstance(sources._sealed, SealedRuntimeSourceReader)
    assert isinstance(sources._sealed._index._index, SqlPrivacyWindowIndex)
    assert isinstance(service._privacy_openings._runtime, ProtectedRuntimeOpenings)
    assert isinstance(service._privacy_openings._runtime._index, SqlRuntimeOpeningIndex)
    assert service._history_members._runtime_sources is sources
    assert service._history_members._run_queries is service._native._queries


@pytest.mark.parametrize("usage_based", [False, True])
async def test_default_api_and_worker_construct_same_protected_sources_without_io(
    composition: SimpleNamespace,
    usage_based: bool,
) -> None:
    runtime = composition.runtime
    assert runtime.evaluation_runs._privacy_openings._runtime is runtime.privacy_runtime_openings
    assert isinstance(runtime.privacy_runtime_openings, ProtectedRuntimeOpenings)
    assert isinstance(runtime.privacy_runtime_openings._index, SqlRuntimeOpeningIndex)
    api = api_reads._evaluation_result_reader(runtime, composition.client, usage_based=usage_based)
    worker = worker_sources._evaluation_adjudications(
        composition.settings,
        composition.engine,
        composition.client,
        usage_based=usage_based,
    )
    require_graph(api._adjudications)
    require_graph(worker)
    assert isinstance(worker._journals, EvaluationJournalReconciliationService)
    assert isinstance(worker._journals._requests, SqlEvaluationJournalRequests)
    assert worker._journals._requests._contents is worker._contents
    for service in (api._adjudications, worker):
        if usage_based:
            assert service._privacy is not None
            privacy_sources = service._privacy._sources
            assert isinstance(privacy_sources, SealedPrivacySupplementReader)
            sealed = privacy_sources._sealed
            assert service._source_session == sealed.cohort
            assert isinstance(service._contents, SqlEvaluationContentSources)
            assert service._contents._materialization is not None
            run_session = service._run_source_session
            assert isinstance(run_session, partial)
            assert run_session.func == service._contents._materialization.cohort
            assert run_session.keywords == {"sealed": sealed}
        assert isinstance(service._journals, EvaluationJournalReconciliationService)
        assert isinstance(service._journals._requests, SqlEvaluationJournalRequests)
        for contents in (service._contents, service._journals._requests._contents):
            assert isinstance(contents, SqlEvaluationContentSources)
            materialization = contents._materialization
            assert (
                isinstance(materialization, CaseSourceMaterialization)
                if usage_based
                else (materialization is None)
            )
            inventory = contents._inventory
            decisions = inventory._decisions
            assert isinstance(decisions, SqlEvaluationDecisionSources)
            messages = decisions._message_sources
            assert isinstance(messages, SqlEvaluationMessageSources)
            for composer in (messages._composer, messages._reference_composer):
                if composer is None:
                    continue
                checker = decisions._checker
                for validator in (
                    checker.validator,
                    checker.semantic_validator,
                    checker.native_argument_validator,
                ):
                    assert composer.supports_contract(validator.contract)
                    assert composer._schemas[validator.contract].encode() == validator.schema_bytes
            models = decisions._models
            assert isinstance(models, SqlEvaluationModelSources)
            assert inventory._materialization is materialization
            assert decisions._materialization is materialization
            assert models._materialization is materialization
    composition.connect.assert_not_awaited()


async def test_guard_factory_defers_construction_and_uses_the_entry_client(
    composition: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_factory = worker_sources._evaluation_adjudications
    factory = Mock(wraps=original_factory)
    monkeypatch.setattr(worker_sources, "_evaluation_adjudications", factory)
    actual_guard = SimpleNamespace(require_closed=AsyncMock(return_value=None))
    guard_constructor = Mock(return_value=actual_guard)
    monkeypatch.setattr(worker_sources, "EvaluationSealedClosureGuard", guard_constructor)
    collector = software_collector()
    run = uuid4()
    guard = worker_sources.evaluation_source_closure_guard(
        composition.settings,
        composition.engine,
        collector,
        run,
    )
    factory.assert_not_called()
    guard_constructor.assert_not_called()
    await guard.require_closed(composition.client)
    factory.assert_called_once_with(
        composition.settings,
        composition.engine,
        composition.client,
        usage_based=True,
    )
    actual_guard.require_closed.assert_awaited_once_with(composition.client)
    assert guard_constructor.call_args.args[0:2] == (collector, run)
    assert (
        guard_constructor.call_args.kwargs["expected_namespace"]
        == composition.settings.temporal_namespace
    )
    composition.connect.assert_not_awaited()


@pytest.mark.parametrize("deny_collector", [False, True])
async def test_actual_deferred_guard_cannot_poll_before_authority_and_native_closure(
    tmp_path: Path,
    composition: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    deny_collector: bool,
) -> None:
    state = await prepared(tmp_path, monkeypatch, deny=deny_collector)
    # Use actual source constructors over a connection-refusing engine; only
    # the native closure transport is doubled, with an explicit refusal.
    factory = Mock(wraps=worker_sources._evaluation_adjudications)
    monkeypatch.setattr(worker_sources, "_evaluation_adjudications", factory)
    native_guard = SimpleNamespace(
        require_closed=AsyncMock(side_effect=InvalidMutation("business sources remain open"))
    )
    monkeypatch.setattr(
        worker_sources, "EvaluationSealedClosureGuard", Mock(return_value=native_guard)
    )
    guard = worker_sources.evaluation_source_closure_guard(
        state.settings,
        state.engine,
        state.subject,
        uuid4(),
    )
    with pytest.raises(ValueError if deny_collector else InvalidMutation):
        await host.run_evaluation_only_worker(
            state.settings,
            state.subject,
            state.costs,
            closure_guard=guard,
            enabled=True,
        )
    assert not state.workers
    state.lifecycle.assert_not_awaited()
    state.costs.collect.assert_not_awaited()
    if deny_collector:
        factory.assert_not_called()
        state.connect.assert_not_awaited()
    else:
        factory.assert_called_once()
        state.connect.assert_awaited_once()
        native_guard.require_closed.assert_awaited_once_with(state.connect.return_value)


async def test_actual_deferred_guard_success_keeps_only_existing_evaluation_activities_and_costs(
    tmp_path: Path,
    composition: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = await prepared(tmp_path, monkeypatch)
    order: list[str] = []

    async def closed(client: Any) -> None:
        order.append("guard")

    monkeypatch.setattr(
        worker_sources,
        "EvaluationSealedClosureGuard",
        Mock(return_value=SimpleNamespace(require_closed=closed)),
    )
    original_worker = cast(Any, host).Worker

    def worker(*args: Any, **kwargs: Any) -> Any:
        order.append("worker")
        return original_worker(*args, **kwargs)

    monkeypatch.setattr(host, "Worker", worker)
    guard = worker_sources.evaluation_source_closure_guard(
        state.settings,
        state.engine,
        state.subject,
        uuid4(),
    )
    await host.run_evaluation_only_worker(
        state.settings,
        state.subject,
        state.costs,
        closure_guard=guard,
        enabled=True,
    )
    assert order == ["guard", "worker", "worker"]
    assert len(state.workers) == 2
    owner = state.workers[1].activities[0].__self__
    assert owner.service.closed_task_costs is state.costs
    state.costs.collect.assert_not_awaited()
    state.connect.assert_awaited_once()
