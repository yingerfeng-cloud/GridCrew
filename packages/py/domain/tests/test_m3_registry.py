from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    AssetVersionReference,
    payload_checksum,
)
from gridcrew_domain.registry import (
    DeploymentBinding,
    RegistryDefinition,
    RegistryVersion,
    canonical_object,
)

SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}


def definition(kind: AssetKind = AssetKind.SKILL) -> RegistryDefinition:
    binding = DeploymentBinding(
        kind=kind,
        binding_id="test.capability.v1",
        implementation_digest="a" * 64,
        input_schema_checksum=payload_checksum(SCHEMA),
        output_schema_checksum=payload_checksum(SCHEMA),
        workflow_type="TestWorkflow" if kind is AssetKind.WORKFLOW else None,
        workflow_build_id="test-build" if kind is AssetKind.WORKFLOW else None,
        workflow_contract_version=1 if kind is AssetKind.WORKFLOW else None,
    )
    return RegistryDefinition(
        "测试能力", json.dumps(SCHEMA), json.dumps(SCHEMA), binding, '{"risk":"low"}'
    )


@pytest.mark.parametrize(
    "kind", [AssetKind.SKILL, AssetKind.WORKFLOW, AssetKind.TOOL, AssetKind.CONNECTOR]
)
def test_version_checksum_includes_scope_identity_schemas_and_binding(kind: AssetKind) -> None:
    value = definition(kind)
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    object_id = uuid4()
    payload = {
        "kind": kind.value,
        "scope": scope.to_payload(),
        "object_id": str(object_id),
        "version": 1,
        "definition": value.to_payload(),
    }
    reference = AssetVersionReference(kind, scope, object_id, 1, payload_checksum(payload))
    version = RegistryVersion(reference, value)
    assert version.snapshot_payload() == payload
    with pytest.raises(ValueError, match="checksum"):
        replace(version, reference=replace(reference, version=2))
    exported = version.snapshot_payload()
    exported["definition"]["details"]["risk"] = "critical"  # type: ignore[index]
    assert version.snapshot_payload() == payload


@pytest.mark.parametrize(
    "invalid", [{"price": 0.1}, {"value": float("nan")}, {1: "bad"}, {"value": object()}]
)
def test_canonical_content_rejects_nonportable_json(invalid: object) -> None:
    with pytest.raises(ValueError):
        canonical_object(invalid)


def test_canonical_content_enforces_byte_depth_and_node_limits() -> None:
    with pytest.raises(ValueError, match="byte"):
        canonical_object({"text": "电" * 50000})
    value: dict[str, object] = {}
    for _ in range(26):
        value = {"child": value}
    with pytest.raises(ValueError, match="structural"):
        canonical_object(value)
    with pytest.raises(ValueError, match="structural"):
        canonical_object({"many": [None] * 8192})


def test_binding_schema_and_kind_drift_are_rejected() -> None:
    value = definition()
    with pytest.raises(ValueError, match="schema does not match"):
        replace(value, input_schema_json='{"type":"object"}')
    with pytest.raises(ValueError, match="workflow binding"):
        replace(value.binding, kind=AssetKind.WORKFLOW)
    with pytest.raises(ValueError, match="only workflow"):
        replace(value.binding, workflow_type="UnexpectedWorkflow")


def test_canonical_hash_is_independent_of_input_field_order() -> None:
    assert canonical_object({"b": 2, "a": "电力"}) == '{"a":"电力","b":2}'
