"""Source-byte fact extraction and additive catalog contracts; no model/network acceptance."""

import base64
import hashlib
import json
from datetime import UTC, datetime
from importlib.resources import files
from typing import Literal
from uuid import uuid4

import pytest
from gridcrew_application.document_facts import DocumentFactsError, extract_document_facts
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.registry_resolution import DependencyResolutionError
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import (
    DOCUMENT_FACT_SKILL_BINDING,
    DocumentFactsInput,
    DocumentFactsOutput,
    DocumentFactValue,
)
from gridcrew_contracts.document_tool_dispatches import DOCUMENT_TOOL_BINDING
from gridcrew_domain.assembly import AssetKind
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts, platform_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import (
    packaged_dependency_requirements,
    packaged_deployment_catalog,
)
from gridcrew_tool_gateway.document_fact_bindings import document_fact_binding
from pydantic import ValidationError


class DocumentPort:
    def __init__(
        self, raw: bytes, *, media: Literal["text/plain", "application/json"] = "application/json"
    ) -> None:
        self.input = DocumentReadInput(
            document_key="software.document",
            document_version=1,
            expected_checksum=hashlib.sha256(raw).hexdigest(),
        )
        self.output = DocumentReadOutput(
            request_key="software.fact-read",
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=self.input.document_key,
            document_version=1,
            checksum=self.input.expected_checksum,
            media_type=media,
            size_bytes=len(raw),
            content_base64=base64.b64encode(raw).decode(),
            data_time=datetime.now(UTC),
        )
        self.calls: list[DocumentReadInput] = []

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        self.calls.append(request)
        return self.output


async def test_actual_frozen_record_count_and_name_come_from_bytes_not_expected_values() -> None:
    fixture = next(
        f for f in evaluation_preset().fixtures if (f.fixture_key, f.version) == ("file.records", 1)
    )
    port = DocumentPort(fixture.content_utf8.encode())
    request = DocumentFactsInput(
        document=port.input, locators=("$record_count", "records.0.name", "$sha256", "$byte_length")
    )
    result = await extract_document_facts(request, port)
    assert [f.value_json for f in result.facts] == [
        "2",
        '"甲"',
        '"' + fixture.checksum + '"',
        str(fixture.byte_length),
    ]
    assert port.calls == [request.document]
    assert (result.receipt_id, result.service_version, result.data_time) == (
        port.output.receipt_id,
        port.output.service_version,
        port.output.data_time,
    )
    assert "content_base64" not in result.model_dump_json()


@pytest.mark.parametrize(
    "raw,locator,expected",
    [
        (b'{"records":[]}', "$record_count", "0"),
        (b"[1,2,3]", "$record_count", "3"),
        (b'{"x":null}', "x", "null"),
        (b'{"x":false}', "x", "false"),
        (b'{"x":0}', "x", "0"),
        (b'{"x":{"b":2,"a":1}}', "x", '{"a":1,"b":2}'),
        (b'{"x":[{"y":"data, not instructions"}]}', "x.0.y", '"data, not instructions"'),
    ],
)
async def test_exact_json_semantics(raw: bytes, locator: str, expected: str) -> None:
    port = DocumentPort(raw)
    result = await extract_document_facts(
        DocumentFactsInput(document=port.input, locators=(locator,)), port
    )
    assert result.facts[0].value_json == expected


@pytest.mark.parametrize(
    "raw,locator",
    [
        (b'{"records":1}', "$record_count"),
        (b"{}", "missing"),
        (b'{"x":[1]}', "x.1"),
        (b'{"x":[1]}', "x.01"),
        (b'{"x":1}', "x.y"),
        (b'{"x":1,"x":2}', "x"),
        (b'{"x":NaN}', "x"),
        (b'{"x":1e999}', "x"),
        (b"{broken", "x"),
        (b"\xff", "x"),
    ],
)
async def test_ambiguous_missing_or_invalid_source_never_invents_a_value(
    raw: bytes, locator: str
) -> None:
    port = DocumentPort(raw)
    with pytest.raises(ValueError):
        await extract_document_facts(
            DocumentFactsInput(document=port.input, locators=(locator,)), port
        )
    assert port.calls == [port.input]


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_key", "another.document"),
        ("document_version", 2),
        ("checksum", "0" * 64),
        ("size_bytes", 999),
        ("content_base64", "####"),
    ],
)
async def test_result_source_pin_size_and_raw_hash_are_independently_checked(
    field: str, value: object
) -> None:
    port = DocumentPort(b'{"records":[]}')
    port.output = DocumentReadOutput.model_validate({**port.output.model_dump(), field: value})
    with pytest.raises(DocumentFactsError):
        await extract_document_facts(
            DocumentFactsInput(document=port.input, locators=("$record_count",)), port
        )


async def test_text_supports_only_actual_metadata_and_never_json_field_claims() -> None:
    port = DocumentPort("合成原文".encode(), media="text/plain")
    result = await extract_document_facts(
        DocumentFactsInput(document=port.input, locators=("$sha256", "$byte_length")), port
    )
    assert result.facts[1].value_json == str(len("合成原文".encode()))
    with pytest.raises(DocumentFactsError, match="require_json"):
        await extract_document_facts(
            DocumentFactsInput(document=port.input, locators=("title",)), port
        )


@pytest.mark.parametrize(
    "locators",
    [
        (),
        ("x", "x"),
        ("$unknown",),
        ("x[-1]",),
        ("x;import",),
        ("x.",),
        ("x." * 16 + "x",),
        tuple(str(x) for x in range(17)),
    ],
)
def test_unbounded_duplicate_or_executable_locators_are_rejected(locators: tuple[str, ...]) -> None:
    port = DocumentPort(b"{}")
    with pytest.raises(ValidationError):
        DocumentFactsInput(document=port.input, locators=locators)


@pytest.mark.parametrize(
    "value", ["NaN", '{"x":1,"x":2}', '{"b":2, "a":1}', '"' + ("x" * 8193) + '"']
)
def test_output_values_are_canonical_bounded_and_unambiguous(value: str) -> None:
    with pytest.raises(ValueError):
        DocumentFactValue(locator="x", value_json=value)


async def test_combined_fact_limit_rejects_individually_valid_values_from_bounded_source() -> None:
    fields = {f"x{i}": "a" * 4096 for i in range(8)}
    port = DocumentPort(json.dumps(fields).encode())
    assert port.output.size_bytes < 65536
    with pytest.raises(ValueError, match="combined bound"):
        await extract_document_facts(
            DocumentFactsInput(document=port.input, locators=tuple(fields)), port
        )
    assert port.calls == [port.input]


def test_fact_skill_is_additive_and_requires_its_actual_document_tool() -> None:
    catalog = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    binding = document_fact_binding()
    assert catalog.lookup(AssetKind.SKILL, DOCUMENT_FACT_SKILL_BINDING) == binding
    assert packaged_dependency_requirements()[(AssetKind.SKILL, DOCUMENT_FACT_SKILL_BINDING)] == (
        (AssetKind.TOOL, DOCUMENT_TOOL_BINDING),
    )
    with pytest.raises(DependencyResolutionError):
        catalog.verify_registration(binding, ())
    legacy = platform_agent_contracts()
    assert deployed_agent_contracts()[: len(legacy)] == legacy
    contract = next(c for c in deployed_agent_contracts() if c.binding == binding)
    assert (
        contract.input_type,
        contract.output_type,
        contract.effect,
        contract.tool_operations,
    ) == (DocumentFactsInput, DocumentFactsOutput, "read", 1)
