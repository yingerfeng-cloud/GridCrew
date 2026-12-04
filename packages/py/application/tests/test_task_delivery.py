"""Real completed file results into bounded final content; SQL/native/blob remain doubles."""

import hashlib
import json

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    task_delivery_request_checksum,
)
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from pydantic import ValidationError

from tests.fixtures.m3_delivery import delivery_fixture


@pytest.mark.parametrize("multiple", [False, True])
async def test_delivery_aggregates_actual_completed_skill_facts_and_exact_receipts(
    monkeypatch: pytest.MonkeyPatch, multiple: bool
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=multiple)
    assembler = TaskAgentDeliveryAssembler(d.f.outputs)
    before = {model: len(rows) for model, rows in d.f.f.f.rows.items()}
    uploads = len(d.f.store.uploads)
    first, second = await assembler.prepare(d.request), await assembler.prepare(d.request)
    assert first == second
    assert hashlib.sha256(first.content).hexdigest() == first.checksum
    assert (
        TaskAgentDeliveryDocument.model_validate_json(first.content, strict=True) == first.document
    )
    assert first.document.task_id == d.request.decision.task_id
    assert first.document.plan == d.request.plan
    assert first.document.request_checksum == task_delivery_request_checksum(d.request)
    assert first.document.tool_operations == len(first.document.results) == (2 if multiple else 1)
    original = {r.step_key: r for r in d.request.receipts}
    assert {r.receipt.step_key: r.receipt for r in first.document.results} == original
    for item in first.document.results:
        assert item.result.kind == "file_verification" and item.result.facts.result == "verified"
        assert item.result.facts.checks == (
            "version",
            "sha256",
            "size",
            "media_type",
            "utf8",
            "json",
        )
    assert {model: len(rows) for model, rows in d.f.f.f.rows.items()} == before
    assert len(d.f.store.uploads) == uploads
    assert "content" not in repr(first) and "document" not in repr(first)
    body = json.loads(first.content)
    assert set(body) == {
        "profile",
        "scope",
        "task_id",
        "release",
        "input_revision",
        "run_generation",
        "request_checksum",
        "plan",
        "results",
        "tool_operations",
    }
    d.native.denied = True
    with pytest.raises(ModelExecutionProofRejected):
        await assembler.prepare(d.request)


async def test_direct_file_tool_delivery_keeps_actual_inspection_instead_of_skill_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch, include_tool=True)
    material = await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)
    step = next(r for r in material.document.results if r.result.kind == "file_inspection")
    assert step.receipt == next(r for r in d.request.receipts if r.capability.kind == "tool")
    assert step.result.kind == "file_inspection"
    assert step.result.facts.character_count > 0 and step.result.facts.json_valid is True
    assert material.document.tool_operations == 2
    assert {r.result.kind for r in material.document.results} == {
        "file_inspection",
        "file_verification",
    }


async def test_constructed_incomplete_request_is_rejected_before_source_read_without_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch)
    count = d.native.calls
    with pytest.raises(InvalidMutation) as error:
        await TaskAgentDeliveryAssembler(d.f.outputs).prepare(
            d.request.model_copy(update={"receipts": ()})
        )
    assert d.native.calls == count and "input_value" not in str(error.value)


@pytest.mark.parametrize("change", ["missing", "extra", "type", "copy", "capability"])
async def test_content_refuses_incomplete_unsupported_or_constructed_output_values(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    d = await delivery_fixture(monkeypatch)
    actual = await d.f.outputs.read_delivery(d.request)
    key = next(iter(actual))
    if change == "missing":
        actual.pop(key)
    elif change == "extra":
        actual["unplanned"] = actual[key]
    elif change == "type":
        actual[key] = FrozenContract()
    elif change == "copy":
        actual[key] = actual[key].model_copy(update={"line_count": -1})
    else:
        facts = actual[key].model_dump()
        actual[key] = FileInspectionOutput.model_validate(
            {k: v for k, v in facts.items() if k not in {"result", "checks"}}
            | {"character_count": facts["size_bytes"]}
        )

    class Boundary:
        async def read_delivery(
            self, request: TaskAgentDeliveryRequest
        ) -> dict[str, FrozenContract]:
            assert request == d.request
            return actual

    with pytest.raises(InvalidMutation) as error:
        await TaskAgentDeliveryAssembler(Boundary()).prepare(d.request)
    assert "input_value" not in str(error.value)


@pytest.mark.parametrize(
    "change", ["missing", "order", "dependencies", "count", "generation", "release", "typed_kind"]
)
async def test_serialized_delivery_cannot_disagree_with_complete_plan_or_identity(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=True)
    material = await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)
    body = json.loads(material.content)
    if change == "missing":
        body["results"].pop()
    elif change == "order":
        body["results"].reverse()
    elif change == "dependencies":
        body["results"][0]["depends_on"] = [body["results"][1]["receipt"]["step_key"]]
    elif change == "count":
        body["tool_operations"] = 0
    elif change == "generation":
        body["run_generation"] += 1
    elif change == "release":
        body["release"]["checksum"] = "0" * 64
    else:
        body["results"][0]["result"]["kind"] = "document_read"
    with pytest.raises(ValidationError):
        TaskAgentDeliveryDocument.model_validate_json(json.dumps(body), strict=True)
