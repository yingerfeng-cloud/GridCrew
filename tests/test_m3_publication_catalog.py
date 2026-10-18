"""Default metadata and planning do not grant an unpinned or unapproved write."""

from importlib.resources import files

import pytest
from gridcrew_api.registry_catalog import describe_registry_implementation
from gridcrew_application.registry_resolution import DependencyResolutionError
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_TOOL_BINDING,
)
from gridcrew_domain.assembly import AssetKind
from gridcrew_tool_gateway.agent_contracts import (
    deployed_agent_contracts,
    platform_agent_contracts,
)
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog


def test_authoring_and_runtime_require_actual_connector_for_packaged_publication_tool() -> None:
    catalog = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    tool = catalog.lookup(AssetKind.TOOL, PUBLICATION_TOOL_BINDING)
    description = describe_registry_implementation(tool)
    assert [(c.kind, c.binding_id) for c in description.required_bindings] == [
        ("connector", PUBLICATION_CONNECTOR_BINDING)
    ]
    with pytest.raises(DependencyResolutionError, match="declared deployed dependencies"):
        catalog.verify_registration(tool, ())
    assert description.availability == "packaged_runtime_unverified"


def test_one_deployed_write_contract_keeps_diagnostic_read_subset_and_L3_tool_budget() -> None:
    read = platform_agent_contracts()
    all_contracts = deployed_agent_contracts()
    assert all_contracts[: len(read)] == read
    assert all(c.effect == "read" for c in read)
    writes = [c for c in all_contracts if c.effect == "write"]
    assert len(writes) == 1
    assert writes[0].binding.binding_id == PUBLICATION_TOOL_BINDING
    assert writes[0].tool_operations == 3
