"""Boundary serialization and domain conversion, without a database or routes."""

import json
from uuid import UUID

import pytest
from gridcrew_application.assembly import draft_from_contract
from gridcrew_contracts.assembly import AssemblyDraftContract, CapabilitySchemasContract
from gridcrew_domain.assembly import (
    AssemblyDraftRevision,
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from pydantic import ValidationError


def draft_payload() -> dict[str, object]:
    scope = AssetScope(UUID(int=1), UUID(int=2), UUID(int=3))
    position = AssetVersionReference(AssetKind.POSITION, scope, UUID(int=4), 1, "a" * 64)
    skill = AssetVersionReference(AssetKind.SKILL, scope, UUID(int=8), 2, "b" * 64)
    return AssemblyDraftRevision(
        scope,
        UUID(int=5),
        UUID(int=6),
        UUID(int=7),
        1,
        position,
        ("核验文件",),
        (DependencyDescriptor(skill, "file.verify.v1", "c" * 64),),
    ).to_payload()


def test_assembly_round_trip_preserves_identity_and_body_checksum() -> None:
    payload = draft_payload()
    contract = AssemblyDraftContract.model_validate_json(json.dumps(payload), strict=True)
    restored = draft_from_contract(contract)
    assert restored.to_payload() == payload
    assert restored.content_checksum == payload_checksum(payload)
    assert AssemblyDraftContract.model_validate_json(contract.model_dump_json()) == contract


@pytest.mark.parametrize("revision", [True, "1", 0])
def test_contract_rejects_coerced_revisions(revision: object) -> None:
    payload = draft_payload()
    payload["revision"] = revision
    with pytest.raises(ValidationError):
        AssemblyDraftContract.model_validate(payload)


def test_contract_rejects_execution_authority_fields() -> None:
    payload = draft_payload()
    payload["execution_authorized"] = True
    with pytest.raises(ValidationError, match="Extra inputs"):
        AssemblyDraftContract.model_validate(payload)


def test_schema_description_checksums_are_verified() -> None:
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    contract = CapabilitySchemasContract(
        input_schema_json=json.dumps(schema),
        output_schema_json=json.dumps(schema),
        input_schema_checksum=payload_checksum(schema),
        output_schema_checksum=payload_checksum(schema),
    )
    assert contract.schema_version == 1
    with pytest.raises(ValidationError, match="checksum mismatch"):
        CapabilitySchemasContract.model_validate(
            {**contract.model_dump(), "output_schema_checksum": "0" * 64}
        )


@pytest.mark.parametrize(
    "raw",
    ['{"type":"array"}', '{"type":"object","type":"object"}', '{"type":"object","minimum":NaN}'],
)
def test_schema_descriptions_reject_ambiguous_or_non_object_data(raw: str) -> None:
    with pytest.raises(ValidationError):
        CapabilitySchemasContract(
            input_schema_json=raw,
            output_schema_json=raw,
            input_schema_checksum="a" * 64,
            output_schema_checksum="a" * 64,
        )
