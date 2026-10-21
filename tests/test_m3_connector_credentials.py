"""Exact server target enrollment and per-request credentials over declared IAM data ports."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.document_connector import ConnectorReadError, ConnectorReadPermit
from gridcrew_tool_gateway.evaluation_journal_closings import GatewayEvaluationJournalWindows
from gridcrew_tool_gateway.evaluation_journal_fences import GatewayEvaluationJournalFences
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_worker_agent.evaluation_journal_closings import evaluation_journal_closings
from gridcrew_worker_tool.capability_factory import CapabilityBindings, capability_activities
from gridcrew_worker_tool.publication_preview_activities import PublicationPreviewCredentials
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_service_journals import JournalCase


async def enrolled() -> tuple[JournalCase, ConnectorReadPermit]:
    case = await JournalCase().bind("http://127.0.0.1:18329")
    return case, await case.authority.require_journal_snapshot(case.subject, case.request)


async def test_send_time_credential_rotation_and_removal_are_not_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case, permit = await enrolled()
    resolver = SyntheticConnectorCredentials(case.f.service._targets)
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-one")
    assert await resolver.resolve(permit) == "fixture-one"
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-two")
    assert await resolver.resolve(permit) == "fixture-two"
    monkeypatch.delenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", "fixture-model-key")
    monkeypatch.setenv("GRIDCREW_M3_ARK_API_KEY", "fixture-other-model-key")
    with pytest.raises(ConnectorReadError, match=r"^credential_unavailable$"):
        await resolver.resolve(permit)
    assert "fixture-" not in repr(resolver)


@pytest.mark.parametrize("value", ["", "invalid value", "value\n", "x" * 8193])
async def test_invalid_source_credential_has_a_finite_error(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    case, permit = await enrolled()
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", value)
    with pytest.raises(ConnectorReadError, match=r"^credential_unavailable$"):
        await SyntheticConnectorCredentials(case.f.service._targets).resolve(permit)


@pytest.mark.parametrize(
    "change",
    [
        "tenant",
        "organization",
        "workspace",
        "origin",
        "key",
        "deadline",
        "profile",
        "anonymous_downgrade",
        "actor_tenant",
        "connector_scope",
        "connector_kind",
        "connector_binding",
        "environment_kind",
        "unenrolled",
    ],
)
async def test_modified_or_unenrolled_target_cannot_obtain_source_secret(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    case, original = await enrolled()
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-only")
    permit, catalog = original, case.f.service._targets
    if change in {"tenant", "organization", "workspace"}:
        target = replace(
            original.target,
            scope=replace(original.target.scope, **{change + "_id": uuid4()}),
        )
        permit = replace(permit, target=target)
    elif change in {"origin", "key", "deadline", "anonymous_downgrade"}:
        target = {
            "origin": replace(original.target, origin="http://127.0.0.1:18330"),
            "key": replace(original.target, target_key="other.target"),
            "deadline": replace(original.target, request_timeout_seconds=29),
            "anonymous_downgrade": replace(original.target, credential_ref=None),
        }[change]
        permit = replace(permit, target=target)
    elif change == "profile":
        t = original.target
        permit = replace(
            permit,
            target=PublicationTarget(t.target_key, t.scope, t.origin, t.credential_ref),
        )
    elif change == "actor_tenant":
        permit = replace(permit, context=replace(permit.context, tenant_id=uuid4()))
    elif change in {"connector_scope", "connector_kind"}:
        reference = replace(
            permit.connector.reference,
            **(
                {"scope": AssetScope(uuid4())}
                if change == "connector_scope"
                else {"kind": AssetKind.TOOL}
            ),
        )
        permit = replace(permit, connector=replace(permit.connector, reference=reference))
    elif change == "connector_binding":
        permit = replace(permit, connector=replace(permit.connector, binding_id="other.connector"))
    elif change == "environment_kind":
        permit = replace(permit, environment=replace(permit.environment, kind=AssetKind.TOOL))
    else:
        catalog = ConnectorTargetCatalog(())
    with pytest.raises(ConnectorReadError, match=r"^credential_target_mismatch$"):
        await SyntheticConnectorCredentials(catalog).resolve(permit)


async def test_anonymous_and_publication_targets_require_their_exact_enrollment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case, permit = await enrolled()
    monkeypatch.delenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", raising=False)
    anonymous = replace(case.target, credential_ref=None)
    assert (
        await SyntheticConnectorCredentials(ConnectorTargetCatalog((anonymous,))).resolve(
            replace(permit, target=anonymous)
        )
        is None
    )
    target = PublicationTarget(
        case.target.target_key,
        case.target.scope,
        case.target.origin,
        "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
    )
    publication = replace(
        permit,
        target=target,
        connector=replace(permit.connector, binding_id=str(target.payload()["binding_id"])),
    )
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-publication")
    assert (
        await SyntheticConnectorCredentials(ConnectorTargetCatalog((target,))).resolve(publication)
        == "fixture-publication"
    )


def test_tool_factory_shares_default_credentials_across_read_preview_and_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    catalog = ConnectorTargetCatalog(())
    graph = capability_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        Mock(),
        CapabilityBindings(f.collector, f.producer, catalog),
    )
    executor = graph.capabilities._executor
    credentials = executor._document_gateway._credentials
    assert (
        isinstance(credentials, SyntheticConnectorCredentials) and credentials._targets is catalog
    )
    assert graph.publication_previews is not None and executor._publication is not None
    assert graph.publication_previews.executor.credentials.resolver is credentials
    assert isinstance(executor._publication.credentials, PublicationPreviewCredentials)
    assert executor._publication.credentials.resolver is credentials


def test_tool_factory_preserves_explicit_server_owned_credential_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = AgentEvidenceFixture(monkeypatch)
    explicit = Mock()
    graph = capability_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        Mock(),
        CapabilityBindings(f.collector, f.producer, ConnectorTargetCatalog(()), explicit),
    )
    assert graph.capabilities._executor._document_gateway._credentials is explicit


async def test_agent_closing_uses_one_private_catalog_and_credentials_for_windows_and_fences(
    tmp_path: Path,
) -> None:
    case, _permit = await enrolled()
    path = tmp_path / "targets.json"
    path.write_text(json.dumps({"targets": [case.target.payload()]}))
    path.chmod(0o600)
    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    try:
        graph = evaluation_journal_closings(
            generated_settings().model_copy(update={"connector_target_manifest_path": path}),
            engine,
            cast(Client, SimpleNamespace()),
        )
        reader, windows = graph._admission, graph._windows
        assert isinstance(reader, GatewayEvaluationJournalReader)
        assert isinstance(windows, GatewayEvaluationJournalWindows)
        credentials = windows._gateway._credentials
        assert isinstance(credentials, SyntheticConnectorCredentials)
        assert credentials._targets.get(case.f.scope, case.target.target_key) == case.target
        assert reader._gateway._credentials is credentials
        assert isinstance(graph._fences, GatewayEvaluationJournalFences)
        assert graph._fences._gateway._credentials is credentials
    finally:
        await engine.dispose()
