"""Actual startup ordering/cleanup with explicit identity-query and infrastructure doubles."""

import json
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_config.worker_collectors import WorkerCollectorConfigurationError
from gridcrew_persistence.worker_collectors import WorkerCollectorUnavailable
from gridcrew_worker_agent import main as agent
from gridcrew_worker_artifact import main as artifact
from gridcrew_worker_artifact.delivery_factory import DeliveryBindings
from gridcrew_worker_tool import main as tool
from gridcrew_worker_tool.capability_factory import CapabilityBindings

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture


class AfterIdentity(Exception):
    pass


def composition(
    role: str,
    f: CognitiveInvocationFixture,
) -> tuple[ModuleType, dict[str, Any], dict[str, Any]]:
    model = f.collector
    capability = replace(model, principal_id=uuid4())
    delivery = replace(model, principal_id=uuid4())
    if role == "agent":
        return agent, {"bindings": closed_bindings(f)}, {"model": model}
    if role == "tool":
        return (
            tool,
            {
                "bindings": CapabilityBindings(
                    capability,
                    f.producer,
                    ConnectorTargetCatalog(()),
                )
            },
            {"model": model, "capability": capability},
        )
    return (
        artifact,
        {
            "delivery_bindings": DeliveryBindings(
                delivery,
                f.producer,
                ConnectorTargetCatalog(()),
                capability,
            )
        },
        {"model": model, "capability": capability, "delivery": delivery},
    )


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
@pytest.mark.parametrize("refused", [False, True])
async def test_identity_verification_precedes_temporal_and_bucket_and_cleans_owned_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    refused: bool,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        module, kwargs, subjects = composition(role, f)
        path = tmp_path / "collectors.json"
        path.write_text(
            json.dumps(
                {
                    "collectors": [
                        {
                            "purpose": purpose,
                            "tenant_id": str(subject.tenant_id),
                            "service_identity_id": str(uuid4()),
                            "version": 1,
                        }
                        for purpose, subject in subjects.items()
                    ]
                }
            )
        )
        path.chmod(0o600)
        events: list[str] = []
        telemetry = Mock()
        engine = Mock(dispose=AsyncMock())
        monkeypatch.setattr(module, "configure_observability", lambda _: telemetry)
        monkeypatch.setattr(module, "create_database_engine", lambda _, **kw: engine)

        async def verify(*args: object) -> None:
            events.append("identities")
            assert args[0] is engine and args[2] == subjects
            if refused:
                raise WorkerCollectorUnavailable("fixture identity rejected")

        check = AsyncMock(side_effect=verify)
        monkeypatch.setattr(module, "verify_worker_collectors", check)

        async def connect(*args: object, **kw: object) -> None:
            assert events[0] == "identities"
            events.append("temporal")
            raise AfterIdentity

        client = AsyncMock(side_effect=connect)
        monkeypatch.setattr(module, "Client", SimpleNamespace(connect=client))
        bucket = Mock(side_effect=lambda: events.append("bucket"))
        if role == "artifact":
            monkeypatch.setattr(module, "S3ObjectStore", lambda _: Mock(ensure_bucket=bucket))
        settings = generated_settings().model_copy(
            update={
                "runtime_profile": "m3",
                "worker_collectors_path": path,
            }
        )
        with pytest.raises(WorkerCollectorUnavailable if refused else AfterIdentity):
            await module.run_worker(settings, **kwargs)
        check.assert_awaited_once()
        engine.dispose.assert_awaited_once()
        telemetry.shutdown.assert_called_once()
        if refused:
            assert events == ["identities"]
            client.assert_not_awaited()
            bucket.assert_not_called()
        else:
            assert events == (
                ["identities", "bucket", "temporal"]
                if role == "artifact"
                else ["identities", "temporal"]
            )
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("module", [agent, tool, artifact], ids=["agent", "tool", "artifact"])
async def test_core_profile_keeps_existing_startup_without_loading_m3_collector_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: ModuleType,
) -> None:
    def forbidden(*args: object, **kw: object) -> None:
        raise AssertionError("Core startup must not load M3 collector references")

    def before_infrastructure(*args: object, **kw: object) -> None:
        raise AfterIdentity

    monkeypatch.setattr(module, "load_worker_collectors", forbidden)
    monkeypatch.setattr(module, "configure_observability", before_infrastructure)
    with pytest.raises(AfterIdentity):
        await module.run_worker(
            generated_settings().model_copy(
                update={
                    "runtime_profile": "core",
                    "worker_collectors_path": tmp_path / "missing.json",
                }
            )
        )


async def test_manifest_cannot_be_applied_to_an_opaque_prebuilt_cognition_graph(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "collectors.json"
    path.write_text(
        json.dumps(
            {
                "collectors": [
                    {
                        "purpose": "model",
                        "tenant_id": str(uuid4()),
                        "service_identity_id": str(uuid4()),
                        "version": 1,
                    }
                ]
            }
        )
    )
    path.chmod(0o600)

    def forbidden(*args: object, **kw: object) -> None:
        raise AssertionError("An opaque graph cannot bypass the explicit identity binding")

    monkeypatch.setattr(agent, "configure_observability", forbidden)
    with pytest.raises(ValueError, match="explicit cognition bindings"):
        await agent.run_worker(
            generated_settings().model_copy(
                update={
                    "runtime_profile": "m3",
                    "worker_collectors_path": path,
                }
            ),
            cognition=Mock(),
        )


@pytest.mark.parametrize("role", ["agent", "tool", "artifact"])
async def test_malformed_identity_file_stops_before_any_infrastructure_initialization(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    try:
        module, kwargs, _ = composition(role, f)
        path = tmp_path / "collectors.json"
        path.write_text('{"collectors":[],"api_key":"dummy-protected-field"}')
        path.chmod(0o600)

        def forbidden(*args: object, **kw: object) -> None:
            raise AssertionError("Malformed references must reject before infrastructure")

        monkeypatch.setattr(module, "configure_observability", forbidden)
        with pytest.raises(WorkerCollectorConfigurationError) as error:
            await module.run_worker(
                generated_settings().model_copy(
                    update={
                        "runtime_profile": "m3",
                        "worker_collectors_path": path,
                    }
                ),
                **kwargs,
            )
        assert "dummy-protected-field" not in str(error.value)
    finally:
        await f.http.aclose()
