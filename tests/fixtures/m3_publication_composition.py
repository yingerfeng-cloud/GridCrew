"""Production Tool/Artifact factories over explicit SQL/IAM/Blob/export boundary services.

No typed catalog, publication store, Gateway, activity or native verifier is
replaced. The underlying services retain their actual authorization, Registry,
M1 and environment algorithms; identity/data stores are fixture-owned ports.
"""

from types import ModuleType
from typing import Any, cast

import pytest
from gridcrew_persistence.models import ArtifactVersion, TaskInputArtifact
from gridcrew_tool_gateway.document_connector import ConnectorCredentialResolver
from gridcrew_worker_artifact import delivery_factory
from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities
from gridcrew_worker_tool import capability_factory
from gridcrew_worker_tool.capability_factory import CapabilityComposition
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture


def default_publication_composition(
    f: PublicationExecutionFixture, monkeypatch: pytest.MonkeyPatch, client: Client
) -> tuple[CapabilityComposition, TaskAgentDeliveryActivities]:
    # Mirror the actual fixed primary input of the explicitly ported initial Task
    # creation. This is storage adapter data, never a delivery/result success fact.
    inputs = f.base.decision_request.inputs
    source = inputs.input_references[0]
    version = f.p.metadata.versions[source.artifact_id, source.artifact_version]
    f.database.rows[TaskInputArtifact] = [
        TaskInputArtifact(
            tenant_id=inputs.context.scope.tenant_id,
            task_id=inputs.context.owner_id,
            artifact_id=source.artifact_id,
            artifact_version=source.artifact_version,
            input_role="primary",
        )
    ]
    f.database.rows.setdefault(ArtifactVersion, []).append(
        ArtifactVersion(
            tenant_id=inputs.context.scope.tenant_id,
            artifact_id=source.artifact_id,
            version=source.artifact_version,
            checksum=version.checksum,
            size_bytes=version.size_bytes,
            media_type=version.media_type,
            storage_status=version.storage_status,
            scan_status=version.scan_status,
        )
    )
    for module in (capability_factory, delivery_factory):
        _boundaries(module, f, monkeypatch)
    credentials = cast(ConnectorCredentialResolver, f.p.credentials.resolver)
    tool = capability_factory.capability_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        client,
        capability_factory.CapabilityBindings(
            f.base.collector, f.base.producer, f.p.targets, credentials
        ),
    )
    artifacts = delivery_factory.delivery_activities(
        generated_settings(),
        cast(AsyncEngine, None),
        client,
        delivery_factory.DeliveryBindings(
            f.base.collector, f.base.producer, f.p.targets, f.base.collector
        ),
    )
    return tool, artifacts


def _boundaries(
    module: ModuleType, f: PublicationExecutionFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    ports: dict[str, Any] = {
        "async_sessionmaker": f.sessions,
        "AuthorizationService": f.p.authorization,
        "ArtifactService": f.p.artifacts,
        "RegistryService": f.p.registry,
        "RuntimePolicyService": f.base.d.checker._policies,
        "ConnectorEnvironmentService": f.p.environment_service,
        "PlatformService": f.platform,
        "SqlModelInputExportProof": f.p.checks.export,
        "S3ObjectStore": f.p.blobs,
    }
    for name, value in ports.items():

        def construct(*args: Any, _value: Any = value, **kwargs: Any) -> Any:
            return _value

        monkeypatch.setattr(module, name, construct)
