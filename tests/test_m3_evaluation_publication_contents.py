"""Historical publication graph reads; infrastructure ports are explicitly synthetic."""

import asyncio
from dataclasses import replace
from importlib.resources import files as real_files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.evaluation_native import NativeStepFact
from gridcrew_persistence.models import ArtifactEvidenceLink
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


async def test_evaluation_can_produce_the_same_governed_preview_and_publication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gridcrew_tool_gateway import document_publications as gateway

    monkeypatch.setattr(ApprovalSubjectFixture, "purpose", "evaluation")
    f = await PublicationExecutionFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "evaluation-service")
    monkeypatch.setattr(gateway, "_http", transport)
    assert f.p.request.opening.decision.inputs.context.purpose == "evaluation"
    await f.p.executor.execute(f.p.request)
    await f.approved()
    await f.executor.execute(f.request)
    assert transport.phases == ["preview", "lookup", "write"]


async def test_actual_captured_publication_graph_is_read_without_live_authority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    before = list(x.transport.phases)
    result = await x.collect()
    assert len(result.contents) == 2
    assert len(result.publications) == 2
    assert all(p.verification == "captured_graph_verified" for p in result.publications)
    assert not result.pending_publication_registration_ids
    assert result.assessment == "not_scored"
    assert x.transport.phases == before
    assert all(p.service_journal_verification == "not_verified" for p in result.publications)
    assert (
        next(p for p in result.publications if p.kind == "publication").approval_verification
        == "stored_subject_only"
    )


@pytest.mark.parametrize(
    "state,expected",
    [
        ("prepared", "not_sent"),
        ("unknown", "outcome_unknown"),
        ("physical", "physical_receipt_only"),
    ],
)
async def test_missing_capture_never_becomes_a_successful_publication(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str, expected: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path, state=state)
    result = await x.collect()
    publication = next(p for p in result.publications if p.kind == "publication")
    assert publication.verification == expected and publication.evidence_id is None
    assert publication.registration_id in result.pending_publication_registration_ids
    assert not publication.native_result_recorded


async def test_capture_survives_activity_failure_without_claiming_a_native_return(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    run = x.native.runs[0]
    activities = []
    for activity in run.activities:
        fact = activity.fact
        if isinstance(fact, NativeStepFact) and fact.request == x.f.request:
            activity = activity.model_copy(
                update={
                    "fact": fact.model_copy(update={"result": None}),
                    "state": "failed",
                    "result_checksum": None,
                    "failure_code": "native.failure",
                }
            )
        activities.append(activity)
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": tuple(activities)}),)}
    )
    x.refresh_native()
    result = await x.collect()
    value = next(p for p in result.publications if p.kind == "publication")
    assert value.verification == "captured_graph_verified" and not value.native_result_recorded
    assert result.assessment == "not_scored"


async def test_unrecheckable_decision_keeps_native_metadata_but_no_content_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.uncheckable = True
    result = await x.collect()
    assert all(
        p.verification == "not_recheckable" and p.native_result_recorded
        for p in result.publications
    )
    assert len(result.pending_publication_registration_ids) == 2


@pytest.mark.parametrize("kind", ["preview", "publication"])
async def test_coherently_rehashed_raw_blob_still_needs_its_original_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.rewrite_raw(kind, b"{}")
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize(
    "relation,field,value",
    [
        ("publication_preview_raw", "status", "inactive"),
        ("publication_preview_target", "relation_type", "other"),
        ("publication_preview_parameters", "created_by", None),
        ("publication_result_raw", "evidence_id", None),
        ("publication_result_output", "status", "inactive"),
    ],
)
async def test_every_original_artifact_association_is_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relation: str, field: str, value: object
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    link = next(r for r in x.f.database.rows[ArtifactEvidenceLink] if r.relation_type == relation)
    setattr(link, field, uuid4() if value is None else value)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize(
    "action", ["approval:read", "connector:read", "artifact:download", "evidence:read"]
)
async def test_current_auditor_needs_actual_scoped_read_rights(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.f.p.iam.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.collect()


@pytest.mark.parametrize("action", ["approval:read", "connector:read", "artifact:download"])
async def test_revocation_during_actual_content_io_prevents_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.on_bytes = lambda n: x.f.p.iam.denied.add(action) if n == 5 else None
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_link_revocation_after_content_io_is_caught_by_final_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    link = next(
        r
        for r in x.f.database.rows[ArtifactEvidenceLink]
        if r.relation_type == "publication_preview_raw"
    )
    original = x.reader._metadata

    async def revoke(state, ref):  # type: ignore[no-untyped-def]
        value = await original(state, ref)
        if x.byte_reads >= 9:
            link.status = "inactive"
        return value

    monkeypatch.setattr(x.reader, "_metadata", revoke)
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_stored_approval_source_is_not_just_the_receipt_claim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    approval = x.f.request.approval
    assert approval is not None
    row = x.f.base.subject_operations[approval.preparation_operation_id]
    row.result_digest = "a" * 64
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_archived_collector_is_readable_without_reusing_its_execution_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    x.f.base.principals[x.f.base.collector.principal_id].status = "disabled"
    result = await x.collect()
    assert all(p.verification == "captured_graph_verified" for p in result.publications)
    assert x.subject.principal_id != x.f.base.collector.principal_id


async def test_environment_version_change_cannot_be_hidden_by_saved_intent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    service = x.f.p.environment_service
    original = service.get_version
    calls = 0

    async def drift(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        result = await original(*args, **kwargs)
        calls += 1
        if calls >= 3:
            return replace(result, object=replace(result.object, status="disabled"))
        return result

    monkeypatch.setattr(service, "get_version", drift)
    with pytest.raises(InvalidMutation, match="environment"):
        await x.collect()


@pytest.mark.parametrize("error", [TimeoutError, asyncio.CancelledError])
async def test_historical_environment_reads_preserve_timeouts_and_cancellation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: type[BaseException]
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)

    async def fail(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise error

    monkeypatch.setattr(x.f.p.environment_service, "get_version", fail)
    with pytest.raises(InvalidMutation if error is TimeoutError else asyncio.CancelledError):
        await x.collect()


async def test_formal_purpose_does_not_gain_isolated_publication_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts.document_publications import DocumentPublicationInput

    f = await PublicationExecutionFixture.create(monkeypatch)
    opening = f.p.request.opening
    c = opening.decision.inputs.context.model_copy(update={"purpose": "formal"})
    inputs = opening.decision.inputs.model_copy(update={"context": c})
    decision = opening.decision.model_copy(update={"inputs": inputs})
    opening = opening.model_copy(update={"decision": decision})
    with pytest.raises(
        InvalidMutation, match="Formal preview purpose differs from its original Task"
    ):
        await f.p.checks.resources(
            cast(AsyncSession, f.database),
            opening,
            f.p.request.requirement.step_key,
            f.p.request.requirement.capability,
            DocumentPublicationInput(
                source=inputs.input_references[0], publication_key="isolated", expected_version=0
            ),
            f.base.d.subject,
        )


async def test_export_has_no_parameters_targets_model_text_or_artifact_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    x = await EvaluationPublicationFixture.create(monkeypatch, tmp_path)
    result = await x.collect()
    raw = result.model_dump_json()
    for forbidden in (
        "content_base64",
        "endpoint_allowlist",
        "credential_ref",
        "parameters_json",
        "object_key",
        "parsed_decision",
    ):
        assert forbidden not in raw


def test_factory_binds_the_actual_environment_read_store_without_live_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application.connector_environments import ConnectorEnvironmentService
    from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
    from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())
    service = evaluation_sources.evaluation_content_sources(
        generated_settings(), cast(AsyncEngine, None), cast(Client, None)
    )
    assert isinstance(service._contents, SqlEvaluationContentSources)
    environments = service._contents._publication_environments
    assert isinstance(environments, ConnectorEnvironmentService)
    assert isinstance(environments._store, SqlConnectorEnvironmentStore)
    assert environments._registry is service._contents._inventory._registry


@pytest.mark.parametrize(
    "changed_resource",
    [
        "gridcrew_persistence/publication_facts.py",
        "gridcrew_persistence/task_agent_approval_documents.py",
        "gridcrew_contracts/task_publication_results.py",
    ],
)
def test_shared_rule_change_invalidates_the_historical_verifier_fingerprint(
    monkeypatch: pytest.MonkeyPatch, changed_resource: str
) -> None:
    from gridcrew_persistence import evaluation_content_sources as contents
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())

    def fingerprint() -> str:
        service = evaluation_sources.evaluation_content_sources(
            generated_settings(), cast(AsyncEngine, None), cast(Client, None)
        )
        assert isinstance(service._contents, contents.SqlEvaluationContentSources)
        return service._contents._checksum

    original = fingerprint()

    class ChangedResource:
        def __init__(self, value: Traversable, key: str) -> None:
            self.value, self.key = value, key

        def joinpath(self, name: str) -> "ChangedResource":
            return ChangedResource(self.value.joinpath(name), f"{self.key}/{name}")

        def read_bytes(self) -> bytes:
            value = self.value.read_bytes()
            return (
                value + b"\n# synthetic verifier rule change\n"
                if self.key == changed_resource
                else value
            )

    monkeypatch.setattr(
        contents, "files", lambda package: ChangedResource(real_files(package), package)
    )
    assert fingerprint() != original
