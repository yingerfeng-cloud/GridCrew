"""Real content algorithms over explicit infrastructure doubles; no acceptance substitution."""

import asyncio
import base64
import hashlib
import json
from dataclasses import replace
from functools import partial
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.evaluation_content_sources import EvaluationCaseContentSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ArtifactEvidenceLink

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture
from tests.test_m3_evaluation_model_service import NativeDouble


@pytest.mark.parametrize("document", [False, True])
async def test_real_bytes_parameters_and_skill_outputs_are_recomputed(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=document)
    result = await x.collect()
    assert len(result.contents) == 2
    assert all(p.verification == "verified" for p in result.contents)
    assert result.assessment == "not_scored"
    assert all(p.service_journal_verification == "not_verified" for p in result.contents)
    assert x.byte_reads >= 3
    assert x.analysis_reads == 2
    for private in ("content_base64", "excerpt", "object_key", "arguments_json", "candidate_b64"):
        assert private not in result.model_dump_json()


@pytest.mark.parametrize("document", [False, True])
async def test_rehashed_skill_semantic_forgery_cannot_become_verified(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=document)
    body = json.loads(x.f.out.outputs[x.f.out.result.output_artifact_id][2].content)
    body["excerpt" if document else "line_count"] = "伪造引用" if document else 999
    x.rewrite(x.f.out.result, body)
    with pytest.raises(InvalidMutation, match="Skill content"):
        await x.collect()


@pytest.mark.parametrize("field", ["character_count", "line_count"])
async def test_file_tool_is_recomputed_even_when_entire_output_hash_graph_is_changed(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    row = x.f.out.child
    body = json.loads(x.f.out.outputs[row.output_artifact_id][2].content)
    body[field] = 999
    x.rewrite(row, body)
    with pytest.raises(InvalidMutation, match="actual input bytes"):
        await x.collect()


async def test_document_source_hash_is_recomputed_from_actual_decoded_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    row = x.f.out.child
    body = json.loads(x.f.out.outputs[row.output_artifact_id][2].content)
    content = base64.b64decode(body["content_base64"])
    body["content_base64"] = base64.b64encode(b"x" * len(content)).decode()
    x.rewrite(row, body)
    with pytest.raises(InvalidMutation, match="Document content"):
        await x.collect()


async def test_original_http_body_must_equal_the_actual_formal_tool_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    t = x.f.rows[DocumentTransportRecord][0]
    proof = DocumentTransportDocument.model_validate(t.body)
    a, v, d = x.f.out.outputs[proof.raw.artifact_id]
    body = json.loads(d.content)
    body["receipt_id"] = str(uuid4())
    content = assembly_bytes(body)
    sha = hashlib.sha256(content).hexdigest()
    x.f.out.outputs[a.id] = (a, replace(v, checksum=sha), replace(d, checksum=sha, content=content))
    proof = proof.model_copy(update={"raw": proof.raw.model_copy(update={"checksum": sha})})
    t.body, t.checksum, t.raw_checksum = (
        proof.model_dump(mode="json"),
        payload_checksum(proof.model_dump(mode="json")),
        sha,
    )
    with pytest.raises(InvalidMutation, match="HTTP receipt"):
        await x.collect()


@pytest.mark.parametrize("action", ["artifact:download", "employee_release:read"])
async def test_content_requires_its_additional_current_read_permissions(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.collect()


@pytest.mark.parametrize(
    "action",
    [
        "task:read",
        "execution:read",
        "skill:read",
        "tool:read",
        "artifact:read",
        "artifact:download",
        "evidence:read",
        "employee_release:read",
    ],
)
async def test_revocation_after_content_io_prevents_export_of_verified_results(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)

    def revoke(number: int) -> None:
        if number == 4:
            x.f.denied.add(action)

    x.on_bytes = revoke
    with pytest.raises(AuthorizationDenied):
        await x.collect()


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "artifact:download", "employee_release:read"]
)
async def test_final_metadata_io_does_not_hide_permission_revocation(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    original = x.reader._metadata

    async def revoke(state, ref):  # type: ignore[no-untyped-def]
        value = await original(state, ref)
        if x.analysis_reads == 2:
            x.f.denied.add(action)
        return value

    monkeypatch.setattr(x.reader, "_metadata", revoke)
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_original_file_bytes_cannot_be_replaced_under_the_old_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    assert isinstance(x.f.out.parameters, FileInspectionInput)
    ref = x.f.out.parameters.artifact
    a, v, d = x.f.out.outputs[ref.artifact_id]
    x.f.out.outputs[a.id] = (a, v, replace(d, content=b"x" * len(d.content)))
    # The original decision recheck may detect this before the output content reader.
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await x.collect()


async def test_missing_dispatch_cannot_be_upgraded_from_inventory_to_verified_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.f.rows[FileToolDispatchRecord].clear()
    with pytest.raises(InvalidMutation, match="actual dispatch"):
        await x.collect()


async def test_unrecheckable_decision_keeps_results_unverified_without_reading_output_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.uncheckable = True
    result = await x.collect()
    assert all(
        p.verification == "not_recheckable" and p.output_bytes is None for p in result.contents
    )
    assert x.byte_reads == 0


async def test_changed_parameter_analysis_after_io_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.on_analysis = lambda number: setattr(x, "uncheckable", number == 2)
    with pytest.raises(InvalidMutation, match="sources changed"):
        await x.collect()


async def test_result_sql_mutation_during_blob_io_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.on_bytes = lambda _: setattr(x.f.out.result, "created_by", uuid4())
    with pytest.raises(InvalidMutation, match="rows changed"):
        await x.collect()


@pytest.mark.parametrize(
    "field,value", [("status", "inactive"), ("relation_type", "derived_from"), ("created_by", None)]
)
async def test_raw_document_link_needs_current_original_association(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    proof = DocumentTransportDocument.model_validate(x.f.rows[DocumentTransportRecord][0].body)
    link = next(r for r in x.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id)
    setattr(link, field, uuid4() if value is None else value)
    with pytest.raises(InvalidMutation, match="Evidence link"):
        await x.collect()


async def test_raw_link_revoked_after_last_model_read_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    proof = DocumentTransportDocument.model_validate(x.f.rows[DocumentTransportRecord][0].body)
    link = next(r for r in x.f.rows[ArtifactEvidenceLink] if r.id == proof.raw_link_id)

    def change(number: int) -> None:
        if number == 2:
            link.status = "inactive"

    x.on_analysis = change
    with pytest.raises(InvalidMutation, match="Evidence link"):
        await x.collect()


@pytest.mark.parametrize("mode", ["same", "changed", "running"])
async def test_native_history_is_fenced_around_content_reads(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    native = NativeDouble(x.f.native, mode)
    service = EvaluationCaseContentSourceService(
        cast(EvaluationCaseNativeSourceService, native), x.reader
    )
    args = (x.f.base.collector, x.f.native.run_id, 1, x.f.native.case_id)
    if mode == "same":
        assert (await service.read_case(*args)).assessment == "not_scored"
    else:
        with pytest.raises(InvalidMutation):
            await service.read_case(*args)


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
async def test_timeout_is_bounded_and_cancellation_propagates(
    monkeypatch: pytest.MonkeyPatch, error: type[BaseException]
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)

    async def stop(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise error

    monkeypatch.setattr(x.f.artifacts, "download_bounded", stop)
    with pytest.raises(InvalidMutation if error is TimeoutError else asyncio.CancelledError):
        await x.collect()


def test_worker_content_factory_uses_actual_sources_and_inspection_algorithm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
    from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
    from gridcrew_tool_gateway.platform_tools import _inspect_file
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())
    service = evaluation_sources.evaluation_content_sources(
        generated_settings(), cast(AsyncEngine, None), cast(Client, None)
    )
    assert isinstance(service._contents, SqlEvaluationContentSources)
    assert isinstance(service._contents._decisions, SqlEvaluationDecisionSources)
    assert service._contents._inventory._decisions is service._contents._decisions
    assert isinstance(service._contents._file_inspector, partial)
    assert service._contents._file_inspector.func is _inspect_file


@pytest.mark.parametrize("skill", [False, True])
async def test_rehashed_result_parameter_digest_must_match_materialized_original_inputs(
    monkeypatch: pytest.MonkeyPatch, skill: bool
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    row = x.f.out.result if skill else x.f.out.child
    row.body = {**row.body, "parameter_checksum": "b" * 64}
    x.rewrite(row, json.loads(x.f.out.outputs[row.output_artifact_id][2].content))
    with pytest.raises(InvalidMutation, match="parameters differ"):
        await x.collect()


async def test_unavailable_original_handler_does_not_gain_a_content_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    x.reader._contracts = ()
    result = await x.collect()
    assert all(p.verification == "not_recheckable" for p in result.contents)
    assert x.byte_reads == 0


async def test_raw_byte_collector_must_be_the_original_independent_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch, document=True)
    proof = DocumentTransportDocument.model_validate(x.f.rows[DocumentTransportRecord][0].body)
    a, v, d = x.f.out.outputs[proof.raw.artifact_id]
    x.f.out.outputs[a.id] = (a, replace(v, created_by=uuid4()), d)
    with pytest.raises(InvalidMutation, match="byte collector"):
        await x.collect()


@pytest.mark.parametrize("version", [False, True])
async def test_artifact_store_cannot_substitute_another_identity_with_matching_bytes(
    monkeypatch: pytest.MonkeyPatch, version: bool
) -> None:
    x = await EvaluationContentFixture.create(monkeypatch)
    row = x.f.out.result
    a, v, d = x.f.out.outputs[row.output_artifact_id]
    if version:
        v = replace(v, artifact_id=uuid4())
    else:
        a = replace(a, id=uuid4())
    x.f.out.outputs[row.output_artifact_id] = (a, v, d)
    with pytest.raises(InvalidMutation):
        await x.collect()
