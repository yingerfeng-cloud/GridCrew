"""Persistent factory over explicit software SQL/IAM/export/token/storage boundaries."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import gridcrew_worker_agent.factory as factory
import pytest
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_cognition import TaskAgentNativeAttempt
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_persistence.decision_reading import DecisionReadAssets
from gridcrew_persistence.model_budget_admission import BudgetChargeVerification
from gridcrew_worker_agent.cognition import CognitiveActivities
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


def closed_read_assets(f: AgentEvidenceFixture | CognitiveInvocationFixture) -> DecisionReadAssets:
    """Explicit software chat counter plus actual decoding/encoding adapters; no key loader."""
    return DecisionReadAssets(
        f.collector,
        cast(ModelMessageTokenCounter, f),
        encode_chat_payload,
        normalize_transport_receipt,
        ModelCandidateDecoder(),
        is_unaccepted_model_request,
    )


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

        async def native_attempt(
            binding: ModelExecutionBinding, request: ModelCallRequest
        ) -> TaskAgentNativeAttempt:
            # Independent explicit software metadata, not a value copied from
            # the host journal arguments or a guessed live SDK context.
            await f.native(binding, request)
            return TaskAgentNativeAttempt(
                binding=binding,
                activity_id=f.cognition_activity_id,
                attempt=f.cognition_activity_attempt,
                request_checksum=payload_checksum(request.model_dump(mode="json")),
            )

        for name in (
            "TemporalModelExecutionVerifier",
            "RestartTolerantModelExecutionVerifier",
            "RestartTolerantRemainingModelExecutionVerifier",
        ):
            monkeypatch.setattr(
                factory,
                name,
                lambda *a, **k: SimpleNamespace(
                    verify=f.native, verify_inputs=AsyncMock(), native_attempt=native_attempt
                ),
            )
    return factory.cognitive_activities(
        generated_settings(), cast(AsyncEngine, None), client, closed_bindings(f)
    )
