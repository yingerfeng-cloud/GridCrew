"""Actual API composition loads one private target snapshot before infrastructure startup."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_api import runtime as api_runtime
from gridcrew_application.evaluation_journals import EvaluationJournalOpeningService
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.connector_target_configuration import ConnectorTargetConfigurationError
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_service_journals import JournalCase


async def test_api_shares_one_enrolled_target_snapshot_for_document_and_opening_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = await JournalCase().bind("http://127.0.0.1:18329")
    path = tmp_path / "targets.json"
    path.write_text(json.dumps({"targets": [case.target.payload()]}))
    path.chmod(0o600)
    monkeypatch.setattr(api_runtime, "configure_observability", lambda _: Mock())
    resolve = AsyncMock(side_effect=AssertionError("Construction must not resolve credentials"))
    monkeypatch.setattr(SyntheticConnectorCredentials, "resolve", resolve)
    runtime = api_runtime.InfrastructureRuntime(
        generated_settings().model_copy(update={"connector_target_manifest_path": path})
    )
    try:
        credentials = runtime.document_source_gateway._credentials
        assert isinstance(credentials, SyntheticConnectorCredentials)
        assert runtime.connector_environments._targets is credentials._targets
        assert credentials._targets.get(case.f.scope, case.target.target_key) == case.target
        opening = runtime.evaluation_runs._journals
        assert isinstance(opening, EvaluationJournalOpeningService)
        assert isinstance(opening._reader, GatewayEvaluationJournalReader)
        assert opening._reader._gateway._credentials is credentials
        resolve.assert_not_awaited()
        assert runtime.temporal_client is None
    finally:
        await runtime.close()


def test_invalid_target_manifest_rejects_before_logging_database_or_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "targets.json"
    path.write_text('{"targets":[],"api_key":"dummy-private-field"}')
    path.chmod(0o600)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Invalid private configuration must reject before infrastructure I/O")

    for name in ("configure_observability", "create_database_engine", "S3ObjectStore"):
        monkeypatch.setattr(api_runtime, name, forbidden)
    with pytest.raises(ConnectorTargetConfigurationError) as error:
        api_runtime.InfrastructureRuntime(
            generated_settings().model_copy(update={"connector_target_manifest_path": path})
        )
    assert "dummy-private-field" not in str(error.value)
