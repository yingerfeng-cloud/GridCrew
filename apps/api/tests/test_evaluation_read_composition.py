"""Real API source composition with no SQL/socket/provider activity."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_api import runtime as api_runtime
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_config import Environment, Settings
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.evaluation_approval_authorizations import (
    SqlEvaluationApprovalAuthorizations,
)
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_temporal_workflows.evaluation_observation import TemporalEvaluationCollectionObserver
from pydantic import SecretStr
from temporalio.client import Client


async def test_api_historical_readers_use_existing_runtime_authority_and_current_core_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        api_runtime, "configure_observability", lambda _: create_noop_observability()
    )
    runtime = api_runtime.InfrastructureRuntime(
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            env=Environment.TEST,
            database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture"),
            s3_access_key=SecretStr("fixture"),
            s3_secret_key=SecretStr("fixture"),
        )
    )
    try:
        runtime.temporal_client = cast(Client, SimpleNamespace(namespace="composition-only"))
        service = await runtime.evaluation_read_queries()
        assert isinstance(service.observer, TemporalEvaluationCollectionObserver)
        assert service.results is not None
        reader = service.results._adjudications
        assert reader._current_rules is pinned_evaluation_rules
        assert reader._native._queries is runtime.evaluation_run_queries
        approval_reader = reader._native._approval_authorizations
        assert isinstance(approval_reader, SqlEvaluationApprovalAuthorizations)
        assert approval_reader._authorization is runtime.authorization
        assert approval_reader._tasks is runtime.tasks
        assert approval_reader._artifacts is runtime.artifacts
        assert approval_reader._blobs is runtime.object_store
        assert isinstance(reader._contents, SqlEvaluationContentSources)
        assert reader._contents._inventory._authorization is runtime.authorization
        assert isinstance(reader._contents._decisions, SqlEvaluationDecisionSources)
        assert isinstance(reader._contents._decisions._models, SqlEvaluationModelSources)
        runtime.temporal_client = None
        monkeypatch.setattr(runtime, "_connect_temporal", AsyncMock())
        missing = await runtime.evaluation_read_queries()
        assert missing.results is None and missing.observer is None
    finally:
        await runtime.close()
