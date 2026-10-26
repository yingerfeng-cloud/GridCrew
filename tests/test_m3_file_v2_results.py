"""V2 actual byte counts through production publishers; SQL/native/blob are explicit doubles."""

import hashlib
import json
from dataclasses import replace

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2, FileVerificationOutputV2
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from gridcrew_contracts.task_delivery_v2 import parse_task_delivery
from gridcrew_contracts.task_delivery_v3 import TaskAgentDeliveryDocumentV3
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.file_content_v2 import RecordedFileToolV2, recheck_file_output_v2
from pydantic import ValidationError

from tests.fixtures.m3_delivery import delivery_fixture
from tests.fixtures.m3_file_v2_results import delivery_fixture_v2, file_result_fixture_v2


@pytest.mark.parametrize(
    "raw,count",
    [
        (b"[1,2,3]", 3),
        (b"[]", 0),
        (b'{"records":[{},{}],"record_count":999}', 2),
        (b'{"records":[],"record_count":999}', 0),
        (b'{"records":null,"record_count":999}', None),
        (b'{"record_count":999}', None),
        (b"null", None),
    ],
)
async def test_v2_real_dispatch_tool_skill_and_v3_delivery_preserve_actual_count(
    monkeypatch: pytest.MonkeyPatch, raw: bytes, count: int | None
) -> None:
    d = await delivery_fixture_v2(monkeypatch, raw)
    f = d.f
    assert len(f.f.f.rows[ToolCallResult]) == len(f.f.f.rows[SkillRunResult]) == 1
    tool_row = f.f.f.rows[ToolCallResult][0]
    version = f.store.versions[tool_row.output_artifact_id, tool_row.output_artifact_version]
    tool = FileInspectionOutputV2.model_validate_json(
        f.blobs.data[version.object_key][0], strict=True
    )
    assert tool.record_count == count
    material = await TaskAgentDeliveryAssembler(f.outputs).prepare(d.request)
    assert isinstance(material.document, TaskAgentDeliveryDocumentV3)
    assert parse_task_delivery(material.content) == material.document
    facts = material.document.results[0].result
    assert facts.kind == "file_verification_v2" and facts.facts.record_count == count
    assert isinstance(facts.facts, FileVerificationOutputV2)
    assert facts.facts.artifact == tool.artifact and facts.facts.size_bytes == tool.size_bytes
    assert facts.facts.line_count == tool.line_count
    assert hashlib.sha256(material.content).hexdigest() == material.checksum
    with pytest.raises(ValidationError):
        TaskAgentDeliveryDocument.model_validate_json(material.content, strict=True)
    with pytest.raises(ValidationError):
        FileInspectionOutput.model_validate_json(tool.model_dump_json(), strict=True)


async def test_v2_count_tamper_is_rejected_before_any_result_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture_v2(monkeypatch, nested=False)
    observation = await f.gateway.execute(f.request)
    bad = replace(observation, output=observation.output.model_copy(update={"record_count": 999}))
    with pytest.raises(InvalidMutation, match="actual source bytes"):
        await f.publisher.capture(bad)
    assert not f.f.f.rows.get(ToolCallResult)


async def test_v2_source_bytes_are_reread_for_delivery_and_tampering_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture_v2(monkeypatch)
    source = d.f.f.f.f.d.m.references[1]
    key = d.f.store.versions[source.artifact_id, source.artifact_version].object_key
    raw, media = d.f.blobs.data[key]
    d.f.blobs.data[key] = raw.replace(b"1,2", b"1,3"), media
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)


async def test_v1_and_v2_results_keep_distinct_delivery_wire_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = await delivery_fixture(monkeypatch)
    new = await delivery_fixture_v2(monkeypatch)
    old_body = await TaskAgentDeliveryAssembler(old.f.outputs).prepare(old.request)
    new_body = await TaskAgentDeliveryAssembler(new.f.outputs).prepare(new.request)
    assert old_body.document.profile == "gridcrew.task.agent.delivery.v1"
    assert new_body.document.profile == "gridcrew.task.agent.delivery.v3"
    assert "record_count" not in json.loads(old_body.content)["results"][0]["result"]["facts"]
    assert parse_task_delivery(old_body.content) == old_body.document


async def test_reconstruction_refuses_wrong_child_version_and_second_consumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture_v2(monkeypatch, nested=False)
    observation = await f.gateway.execute(f.request)
    parameters, output = observation.dispatch.document.parameters, observation.output
    raw = await f.artifacts.download_bounded(
        observation.dispatch.subject,
        output.artifact.artifact_id,
        output.artifact.artifact_version,
        max_bytes=output.size_bytes,
    )
    assert recheck_file_output_v2(parameters, raw, output) == output
    tools = RecordedFileToolV2(parameters, output)
    assert await tools.inspect_file(parameters) == output
    with pytest.raises(InvalidMutation):
        await tools.inspect_file(parameters)
    old = FileInspectionOutput.model_validate(
        {
            k: v
            for k, v in output.model_dump().items()
            if k not in {"schema_version", "record_count"}
        }
    )
    with pytest.raises(InvalidMutation):
        await RecordedFileToolV2(parameters, old).inspect_file(parameters)


@pytest.mark.parametrize("raw,count", [(b"[]", 0), (b'{"records":null}', None)])
async def test_observer_reports_only_delivered_v2_count_and_never_expected_value(
    monkeypatch: pytest.MonkeyPatch, raw: bytes, count: int | None
) -> None:
    from gridcrew_application.evaluation_delivery_observations import observe_delivered_values

    from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
    from tests.test_m3_evaluation_delivery_observations import dataset, expected

    d = await delivery_fixture_v2(monkeypatch, raw)
    material = await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)
    outputs = await d.f.outputs.read_delivery(d.request)
    value = next(iter(outputs.values()))
    assert isinstance(value, FileVerificationOutputV2)
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    registered = dataset(x)
    fixture = next(v for v in registered.fixtures if v.fixture_key == "file.empty_collection")
    pinned = fixture.model_copy(
        update={
            "artifact": value.artifact,
            "checksum": value.artifact.checksum,
            "size_bytes": value.size_bytes,
            "media_type": value.media_type,
        }
    )
    registered = registered.model_copy(
        update={"fixtures": tuple(pinned if v == fixture else v for v in registered.fixtures)}
    )
    e = expected("file_verify", "file_verify-N10")
    e = e.model_copy(
        update={
            "expected_facts": tuple(
                v.model_copy(
                    update={
                        "source": v.source.model_copy(update={"checksum": value.artifact.checksum}),
                        "value_json": "999",
                    }
                )
                for v in e.expected_facts
            )
        }
    )
    receipt = d.request.receipts[0]
    _, facts, unmapped, missing, unobservable = observe_delivered_values(
        material.document, {receipt.execution_id: value}, registered, e
    )
    key = "file.empty_collection.v1.record_count"
    observed = {v.fact_key: v.value_json for v in facts}
    assert not unmapped and not unobservable
    if count is None:
        assert key in missing and key not in observed
    else:
        assert observed[key] == "0" and key not in missing
