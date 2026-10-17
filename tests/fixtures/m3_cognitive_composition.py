"""Persistent factory over explicit software SQL/IAM/export/token/storage boundaries."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_persistence.model_budget_admission import BudgetChargeVerification
from gridcrew_worker_agent import factory
from gridcrew_worker_agent.cognition import CognitiveActivities
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


def closed_bindings(f: CognitiveInvocationFixture) -> factory.CognitiveBindings:
    return factory.CognitiveBindings(
        collector=f.collector,
        inventory=ModelTargetInventory(ModelGatewaySettings(), f.collector.tenant_id),
        counter=f,
        charges=cast(BudgetChargeVerification, Mock()),
        connector_targets=DiscoverableConnectorTargets(()),
    )


def closed_composition(
    monkeypatch: pytest.MonkeyPatch,
    f: CognitiveInvocationFixture,
    client: Client,
    *,
    native_double: bool,
) -> CognitiveActivities:
    f.grant = replace(f.grant, model_policy_reference=f.prepared.request.policy)
    monkeypatch.setattr(factory, "async_sessionmaker", lambda *a, **k: f)
    monkeypatch.setattr(factory, "AuthorizationService", lambda *a, **k: f.authorization)
    monkeypatch.setattr(factory, "ArtifactService", lambda *a, **k: f.d.artifacts)
    monkeypatch.setattr(factory, "RegistryService", lambda *a, **k: f.d.registry)
    monkeypatch.setattr(factory, "RuntimePolicyService", lambda *a, **k: f.d.policies)
    monkeypatch.setattr(factory, "S3ObjectStore", lambda *a, **k: f.blobs)
    monkeypatch.setattr(factory, "SqlTaskModelBudgetAdmission", lambda *a, **k: f)
    monkeypatch.setattr(
        factory,
        "SqlModelInputExportProof",
        lambda *a, **k: SimpleNamespace(verify_export=AsyncMock()),
    )
    monkeypatch.setattr(
        factory,
        "SqlTaskInputRevisionReader",
        lambda *a, **k: SimpleNamespace(read=AsyncMock(return_value=None)),
    )
    if native_double:
        monkeypatch.setattr(
            factory,
            "TemporalModelExecutionVerifier",
            lambda *a, **k: SimpleNamespace(verify=f.native, verify_inputs=AsyncMock()),
        )
    return factory.cognitive_activities(
        generated_settings(), cast(AsyncEngine, None), client, closed_bindings(f)
    )
