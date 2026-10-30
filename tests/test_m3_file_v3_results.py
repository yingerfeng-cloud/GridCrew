"""Software-only production V3 dispatch/publication/delivery; no real runtime/model claims."""

import json
from dataclasses import replace
from typing import Any, cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.historical_file_tool_authorization_v3 import (
    original_file_tool_authorization_violations_v3,
)
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler
from gridcrew_application.task_file_tools import FileToolDispatchPending
from gridcrew_contracts.document_facts import DocumentFactValue
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2
from gridcrew_contracts.file_inspection_v3 import FileVerificationOutputV3
from gridcrew_contracts.file_tool_authorizations import (
    FILE_TOOL_AUTHORIZATION_KIND,
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
)
from gridcrew_contracts.task_delivery_reader import parse_task_delivery
from gridcrew_contracts.task_delivery_v4 import TaskAgentDeliveryDocumentV4
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from pydantic import ValidationError

from tests.fixtures.m3_delivery import DeliveryFixture
from tests.fixtures.m3_file_v3_results import (
    DeliveryFixtureV3,
    delivery_fixture_v3,
    file_result_fixture_v3,
)


async def test_exact_four_locators_reach_final_delivery_without_unrequested_private_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture_v3(monkeypatch)
    material = await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)
    assert type(material.document) is TaskAgentDeliveryDocumentV4
    assert parse_task_delivery(material.content) == material.document
    item = material.document.results[0].result
    assert item.kind == "file_verification_v3"
    output = item.facts
    assert type(output) is FileVerificationOutputV3
    facts = {f.locator: json.loads(f.value_json) for f in output.facts}
    assert facts == {
        "$sha256": output.artifact.checksum,
        "$byte_length": output.size_bytes,
        "$record_count": 1,
        "records.0.value": "single record",
    }
    assert b"not selected" not in material.content
    assert len(d.f.f.f.rows[ToolCallResult]) == len(d.f.f.f.rows[SkillRunResult]) == 1
    assert material.document.tool_operations == 1
    with pytest.raises(ValidationError):
        FileInspectionOutputV2.model_validate(output.model_dump())


@pytest.mark.parametrize("nested", [False, True])
async def test_one_authorized_source_download_yields_all_facts_and_original_iam_replay(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    f = await file_result_fixture_v3(monkeypatch, nested=nested)
    if nested:
        await f.f.f.writer.register(f.f.f.request)
        await f.attempts.admit(f.f.f.request)
    observation = await f.gateway.execute(f.request)
    pin = observation.output.artifact
    key = f.store.versions[pin.artifact_id, pin.artifact_version].object_key
    assert len([r for r in f.blobs.reads if r[0] == key]) == 1
    rows = [e for e in f.f.f.rows[Evidence] if e.source_kind == FILE_TOOL_AUTHORIZATION_KIND]
    assert len(rows) == 1
    sidecar = FileToolAuthorizationDocument.model_validate(rows[0].verification_details)
    envelope = FileToolAuthorizationEnvelope.model_validate_json(
        f.blobs.data[sidecar.object_key][0]
    )
    assert (
        original_file_tool_authorization_violations_v3(
            envelope, observation.dispatch.document, f.request
        )
        == ()
    )
    assert envelope.iam.checks[-1].action == "artifact:download"
    with pytest.raises(FileToolDispatchPending):
        await f.gateway.execute(f.request)
    assert len([r for r in f.blobs.reads if r[0] == key]) == 1


@pytest.mark.parametrize("tamper", ["fact", "count", "locator"])
async def test_independent_publication_reconstructs_facts_from_actual_bytes(
    monkeypatch: pytest.MonkeyPatch,
    tamper: str,
) -> None:
    f = await file_result_fixture_v3(monkeypatch, nested=False)
    observation = await f.gateway.execute(f.request)
    values: dict[str, Any] = {}
    if tamper == "count":
        values["record_count"] = 999
    else:
        facts = list(observation.output.facts)
        facts[-1] = DocumentFactValue(
            locator="private" if tamper == "locator" else "records.0.value", value_json='"invented"'
        )
        values["facts"] = tuple(facts)
    bad = replace(observation, output=observation.output.model_copy(update=values))
    with pytest.raises(InvalidMutation, match="actual source bytes"):
        await f.publisher.capture(bad)
    assert not f.f.f.rows.get(ToolCallResult)


async def test_current_delivery_rereads_original_bytes_and_rejects_changed_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture_v3(monkeypatch)
    source = d.f.f.f.f.d.m.references[1]
    key = d.f.store.versions[source.artifact_id, source.artifact_version].object_key
    raw, media = d.f.blobs.data[key]
    d.f.blobs.data[key] = raw.replace(b"single record", b"forged record"), media
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await TaskAgentDeliveryAssembler(d.f.outputs).prepare(d.request)


async def test_original_n06_bytes_request_and_four_facts_survive_historical_delivery_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application.evaluation_catalog import evaluation_preset
    from gridcrew_application.model_input_exports import approved_model_payloads

    from tests.fixtures import m3_evaluation_deliveries
    from tests.fixtures.m3_task_delivery_publication import (
        attach_publication,
        install_delivery_input_sources,
    )

    case = next(c for c in evaluation_preset().cases if c.case_id == "file_verify-N06")
    source = case.input_fixture_references[0]
    payload = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None
        and (p.fixture.fixture_key, p.fixture.version) == (source.fixture_key, source.version)
    )

    async def publication(
        monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[DeliveryFixtureV3, SqlTaskAgentDeliveryPublisher]:
        retain = install_delivery_input_sources(monkeypatch)
        d = await delivery_fixture_v3(monkeypatch, payload.content)
        retain(d.f.f.f.f.task)
        return d, attach_publication(cast(DeliveryFixture, d))

    monkeypatch.setattr(m3_evaluation_deliveries, "publication_fixture", publication)
    x = await m3_evaluation_deliveries.EvaluationDeliveryFixture.create(
        monkeypatch, corpus=True, case_id="file_verify-N06"
    )
    observations = await x.collect()
    assert observations.verification == "recorded_graph_verified"
    assert observations.effective_final_delivery
    assert not observations.missing_fact_keys and not observations.unmapped_result_ids
    # The unchanged historical scoring oracle requests two facts; the actual
    # final delivery must still contain all four user-requested observations.
    assert len(observations.facts) == 2
    key = x.store.versions[x.proof.output.artifact_id, x.proof.output.artifact_version].object_key
    delivered = parse_task_delivery(x.blobs.data[key][0])
    actual = delivered.results[0].result.facts
    assert type(actual) is FileVerificationOutputV3
    assert tuple(f.locator for f in actual.facts) == (
        "$sha256",
        "$byte_length",
        "$record_count",
        "records.0.value",
    )
    assert actual.facts[-1].value_json == "1"
    assert observations.result_sources[0].kind == "file_verification_v3"
