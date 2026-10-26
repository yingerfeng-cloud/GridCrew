"""Real default composition, with explicit test SQL/blob/native boundaries and no I/O."""

from typing import cast
from unittest.mock import Mock

import pytest
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2
from gridcrew_persistence.file_skill_results_v2 import SqlFileSkillResultsV2
from gridcrew_persistence.file_tool_authorizations_v2 import SqlFileToolReadAuthorizationsV2
from gridcrew_persistence.file_tool_dispatches_v2 import SqlFileToolDispatchesV2
from gridcrew_persistence.file_tool_results_v2 import SqlFileToolResultsV2
from gridcrew_tool_gateway.file_inspection_v2 import (
    TaskFileInspectionGatewayV2,
    file_inspection_v2_bindings,
)
from gridcrew_tool_gateway.platform_tools import FILE_SKILL_BINDING, FILE_TOOL_BINDING
from gridcrew_worker_tool import capability_factory
from gridcrew_worker_tool.capability_factory import CapabilityBindings, capability_activities
from gridcrew_worker_tool.file_skill_execution_v2 import TaskFileSkillExecutorV2
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_cognitive_composition import closed_read_assets


@pytest.mark.parametrize("read_assets", [False, True])
def test_default_factory_always_wires_both_file_versions_with_shared_current_authority(
    monkeypatch: pytest.MonkeyPatch, read_assets: bool
) -> None:
    fixture = AgentEvidenceFixture(monkeypatch)
    bindings = CapabilityBindings(
        fixture.collector,
        closed_read_assets(fixture) if read_assets else fixture.producer,
        ConnectorTargetCatalog(()),
    )
    # No executor, persistence store or authorization service constructor is replaced.
    composition = capability_activities(
        generated_settings(), cast(AsyncEngine, None), cast(Client, Mock()), bindings
    )
    executor = composition.capabilities._executor
    checks = executor._checks
    gateway, results, skill = (
        executor._file_gateway_v2,
        executor._file_results_v2,
        executor._file_skill_v2,
    )
    assert isinstance(gateway, TaskFileInspectionGatewayV2)
    assert isinstance(results, SqlFileToolResultsV2)
    assert isinstance(skill, TaskFileSkillExecutorV2)
    dispatches = results._dispatches
    assert isinstance(dispatches, SqlFileToolDispatchesV2)
    assert isinstance(dispatches._authorizations, SqlFileToolReadAuthorizationsV2)
    assert isinstance(skill._skills, SqlFileSkillResultsV2)
    assert gateway._authority is dispatches and skill._gateway is gateway
    assert skill._tools is results
    assert dispatches._checks is skill._skills._checks is checks
    assert dispatches._attempts is skill._skills._attempts
    assert dispatches._native is skill._skills._native
    assert results._outputs is skill._skills._outputs is checks._outputs
    assert gateway._artifacts is results._artifacts is checks._artifacts
    assert results._authorization is dispatches._authorizations._authorization
    assert results._authorization is skill._skills._authorization
    assert results._collector is dispatches._authorizations._collector is bindings.collector
    assert dispatches._binding.binding_id == FILE_TOOL_BINDING_V2
    assert skill._skills._binding.binding_id == FILE_SKILL_BINDING_V2
    assert executor._file_gateway._authority is executor._file_results._dispatches
    assert executor._file_results._dispatches._binding.binding_id == FILE_TOOL_BINDING
    assert executor._file_skill._skills._binding.binding_id == FILE_SKILL_BINDING
    assert executor._file_results._dispatches._checks is checks
    assert executor._file_skill._skills._checks is checks
    assert composition.approval_opening is not None
    assert composition.approval_subjects is not None
    assert composition.approval_subjects.authorization is results._authorization
    assert composition.approval_opening._preparer.registry is checks._registry
    assert executor._publication is not None
    assert executor._publication.outputs is checks._outputs


@pytest.mark.parametrize("missing", [FILE_TOOL_BINDING_V2, FILE_SKILL_BINDING_V2])
def test_factory_cannot_fall_back_to_v1_if_a_v2_binding_is_missing(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    fixture = AgentEvidenceFixture(monkeypatch)
    complete = file_inspection_v2_bindings()
    monkeypatch.setattr(
        capability_factory,
        "file_inspection_v2_bindings",
        lambda: tuple(binding for binding in complete if binding.binding_id != missing),
    )
    with pytest.raises(KeyError, match=missing):
        capability_activities(
            generated_settings(),
            cast(AsyncEngine, None),
            cast(Client, Mock()),
            CapabilityBindings(fixture.collector, fixture.producer, ConnectorTargetCatalog(())),
        )
