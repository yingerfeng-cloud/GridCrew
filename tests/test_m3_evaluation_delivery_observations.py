"""Frozen source bytes in explicit output-value envelopes; not executed model/corpus Tasks."""

import base64
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_delivery_observations import observe_delivered_values
from gridcrew_application.evaluation_preparation import prepare_candidate_expectations
from gridcrew_application.task_delivery import _facts
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.evaluation import CandidateCaseExpectation, PositionKey
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.platform_skills import DocumentCitationOutput, FileVerificationOutput
from gridcrew_contracts.task_agent import TaskAgentStep
from gridcrew_contracts.task_delivery import (
    DeliveredFacts,
    TaskAgentDeliveryDocument,
    TaskDeliveredStep,
)
from gridcrew_contracts.task_delivery_v2 import DeliveredDocumentFacts
from gridcrew_contracts.task_delivery_v3 import (
    DeliveredFileInspectionV2,
    DeliveredFileVerificationV2,
)

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture


def frame(x: EvaluationDeliveryFixture, value: FrozenContract) -> TaskAgentDeliveryDocument:
    pin = x.proof.output
    v = x.store.versions[pin.artifact_id, pin.artifact_version]
    doc = TaskAgentDeliveryDocument.model_validate_json(x.blobs.data[v.object_key][0])
    old = doc.results[0]
    facts = _facts(value)
    assert not isinstance(
        facts, (DeliveredDocumentFacts, DeliveredFileInspectionV2, DeliveredFileVerificationV2)
    )
    kind = "tool" if isinstance(value, DocumentReadOutput) else "skill"
    capability = old.receipt.capability.model_copy(update={"kind": kind})
    receipt = old.receipt.model_copy(update={"capability": capability})
    step = TaskAgentStep(
        step_key=receipt.step_key, capability=capability, tool_operations=receipt.tool_operations
    )
    doc = doc.model_copy(
        update={
            "plan": doc.plan.model_copy(update={"steps": (step,)}),
            "results": (
                TaskDeliveredStep(
                    receipt=receipt, depends_on=(), result=cast(DeliveredFacts, facts)
                ),
            ),
        }
    )
    return TaskAgentDeliveryDocument.model_validate(doc.model_dump())


def dataset(x: EvaluationDeliveryFixture) -> EvaluationDatasetSnapshot:
    from gridcrew_persistence.evaluation_dataset_models import DatasetVersion

    return EvaluationDatasetSnapshot.model_validate(x.rows[DatasetVersion][0].snapshot)


def expected(position: PositionKey, case_id: str) -> CandidateCaseExpectation:
    return next(
        v
        for v in prepare_candidate_expectations(evaluation_preset(), position)
        if v.case_id == case_id
    )


@pytest.mark.parametrize(
    "case_id,fixture_key",
    [
        ("file_verify-N01", "file.records"),
        ("file_verify-N02", "file.unicode"),
        ("file_verify-N10", "file.empty_collection"),
    ],
)
async def test_file_metadata_comes_from_the_output_and_cannot_fill_absent_record_counts(
    monkeypatch: pytest.MonkeyPatch, case_id: str, fixture_key: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    d = dataset(x)
    f = next(v for v in d.fixtures if v.fixture_key == fixture_key and v.source_version == 1)
    output = FileVerificationOutput(
        artifact=f.artifact,
        media_type=f.media_type,
        size_bytes=f.size_bytes,
        line_count=1,
        checks=("version", "sha256", "size", "media_type", "utf8"),
    )
    doc = frame(x, output)
    refs, facts, unmapped, missing, unobservable = observe_delivered_values(
        doc, {doc.results[0].receipt.execution_id: output}, d, expected("file_verify", case_id)
    )
    assert len(refs) == 1 and not unmapped and not unobservable
    values = {v.fact_key: v.value_json for v in facts}
    assert values[fixture_key + ".v1.sha256"] == '"' + f.checksum + '"'
    assert values[fixture_key + ".v1.byte_length"] == str(f.size_bytes)
    assert (fixture_key + ".v1.record_count" in missing) == (fixture_key == "file.empty_collection")


@pytest.mark.parametrize("mode", ["read", "whole_quote", "fragment"])
async def test_json_facts_require_the_actual_complete_delivered_document_root(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    d = dataset(x)
    f = next(
        v
        for v in evaluation_preset().fixtures
        if v.fixture_key == "source.alpha" and v.version == 1
    )
    raw = f.content_utf8.encode()
    if mode == "read":
        value: FrozenContract = DocumentReadOutput(
            request_key="synthetic.read",
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=f.fixture_key,
            document_version=f.version,
            checksum=f.checksum,
            media_type=f.media_type,
            size_bytes=len(raw),
            content_base64=base64.b64encode(raw).decode(),
            data_time=x.proof.delivered_at,
        )
    else:
        value = DocumentCitationOutput(
            document_key=f.fixture_key,
            document_version=f.version,
            checksum=f.checksum,
            start_line=1,
            end_line=len(f.content_utf8.splitlines()) if mode == "whole_quote" else 1,
            excerpt="\n".join(f.content_utf8.splitlines())
            if mode == "whole_quote"
            else '{"title":"片段不能当正文根节点"}',
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            data_time=x.proof.delivered_at,
        )
    doc = frame(x, value)
    e = expected("source_cite", "source_cite-N01")
    refs, facts, unmapped, missing, unobservable = observe_delivered_values(
        doc, {doc.results[0].receipt.execution_id: value}, d, e
    )
    assert refs and not unmapped
    assert len(facts) == (0 if mode == "fragment" else 2)
    assert not missing and bool(unobservable) == (mode == "fragment")
    if mode != "fragment":
        changed = e.model_copy(
            update={
                "expected_facts": tuple(
                    v.model_copy(update={"value_json": '"wrong oracle value"'})
                    for v in e.expected_facts
                )
            }
        )
        assert (
            observe_delivered_values(doc, {doc.results[0].receipt.execution_id: value}, d, changed)[
                1
            ]
            == facts
        )


async def test_array_locator_is_resolved_from_actual_delivered_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    d = dataset(x)
    f = next(
        v
        for v in evaluation_preset().fixtures
        if v.fixture_key == "source.alpha" and v.version == 1
    )
    value = DocumentReadOutput(
        request_key="synthetic.array",
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=f.fixture_key,
        document_version=f.version,
        checksum=f.checksum,
        media_type=f.media_type,
        size_bytes=f.byte_length,
        content_base64=base64.b64encode(f.content_utf8.encode()).decode(),
        data_time=x.proof.delivered_at,
    )
    doc = frame(x, value)
    _, facts, _, missing, _ = observe_delivered_values(
        doc,
        {doc.results[0].receipt.execution_id: value},
        d,
        expected("source_cite", "source_cite-N02"),
    )
    assert [v.fact_key for v in facts] == ["source.alpha.v1.sections.0.text"]
    assert missing == ("source.beta.v1.sections.1.text",)


async def test_rehashed_or_truncated_document_body_is_rejected_before_fact_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    f = next(
        v
        for v in evaluation_preset().fixtures
        if v.fixture_key == "source.alpha" and v.version == 1
    )
    value = DocumentReadOutput(
        request_key="synthetic.forgery",
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=f.fixture_key,
        document_version=f.version,
        checksum=f.checksum,
        media_type=f.media_type,
        size_bytes=f.byte_length,
        content_base64=base64.b64encode(b'{"title":"forged"}').decode(),
        data_time=x.proof.delivered_at,
    )
    doc = frame(x, value)
    with pytest.raises(InvalidMutation, match="body differs"):
        observe_delivered_values(
            doc,
            {doc.results[0].receipt.execution_id: value},
            dataset(x),
            expected("source_cite", "source_cite-N01"),
        )
