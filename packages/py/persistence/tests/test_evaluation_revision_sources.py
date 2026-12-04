"""Accepted extra-source SQL identity and current composition checks, without external I/O."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation, ResourceConflict
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    approved_model_payloads,
    classify_model_input,
)
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevision,
    TaskModelInputRevisions,
    task_agent_revision_digest,
)
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.evaluation_requests import EvaluationRequestSourceBinding
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValue, TaskAgentInputValues
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import evaluation_request_inputs as module
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.models import (
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    EmployeeRelease,
    Evidence,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
)
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from sqlalchemy.ext.asyncio import AsyncSession

from packages.py.persistence.tests.test_evaluation_request_inputs import RequestFixture, approved
from tests.fixtures.m3_task_input_revisions import InputRevisionFixture


class RevisionGraph(RequestFixture):
    """Real Dataset/Run writer graph and exact accepted-row/lineage SQL boundaries."""

    @property
    def selected_assignment(self) -> EvaluationCaseTask:
        return cast(
            EvaluationCaseTask,
            next(
                row
                for row in self.rows[EvaluationCaseTask]
                if row.case_id == "file_verify-N04" and row.round_number == 1
            ),
        )

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls in {InputRequest, InputRevision, InputRevisionArtifact, ConnectorSourceRegistration}:
            params = query.compile().params
            result = []
            for row in self.rows.get(cls, []):
                if all(
                    getattr(row, key.rsplit("_", 1)[0]) == value
                    for key, value in params.items()
                    if key != "param_1" and key != "round_1"
                ) and ("round_1" not in params or row.round < params["round_1"]):
                    result.append(row)
            return SimpleNamespace(all=lambda: result)
        return await super().scalars(query)

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls in {ArtifactEvidenceLink, Evidence}:
            params = query.compile().params
            return next(
                (
                    row
                    for row in self.rows.get(cls, [])
                    if all(
                        getattr(row, key.rsplit("_", 1)[0]) == value
                        for key, value in params.items()
                    )
                ),
                None,
            )
        return await super().scalar(query)


async def revision_graph() -> tuple[RevisionGraph, ModelCallInputs, TaskModelInputRevisions]:
    f = RevisionGraph()
    f.promote_requests()
    await f.writer.create(f.subject, f.request_run, "revision-source-graph")
    accepted = await InputRevisionFixture().initialize("artifact")
    initial = cast(ApprovedModelPayload, await approved(f))
    fixture = next(
        p.fixture
        for p in approved_model_payloads()
        if p.fixture is not None and p.fixture.fixture_key == "delivery.claim"
    )
    ref = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=fixture.checksum)
    task = f.selected_task
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    release = accepted.inputs.context.release.model_copy(
        update={
            "object_id": task.employee_release_id,
            "scope": f.suite.snapshot.definition.model_policy.scope,
            "version": f.rows[EmployeeRelease][0].release_version,
            "checksum": f.rows[EmployeeRelease][0].checksum,
        }
    )
    scope = AssetScopeContract(
        tenant_id=task.tenant_id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
    )
    schema = accepted.schema.model_copy(
        update={
            "scope": scope,
            "task_id": task.id,
            "release": release,
            "baseline_input_digest": task.input_digest,
        }
    )
    old = accepted.values(artifact=ref.model_dump(mode="json"))
    values = TaskAgentInputValues(
        fields=(
            TaskAgentInputValue(
                step_key=old.fields[0].step_key,
                parameter="artifact",
                value_json=json.dumps(ref.model_dump(mode="json")),
            ),
        )
    )
    digest = task_agent_revision_digest(task.id, 1, schema, values)
    request = accepted.inputs.model_copy(
        update={
            "input_references": (manifest.goal_input, *manifest.sources, ref),
            "context": accepted.inputs.context.model_copy(
                update={
                    "scope": scope,
                    "owner_id": task.id,
                    "release": release,
                    "actor_principal_id": manifest.execution_principal_id,
                    "input_digest": digest,
                    "purpose": manifest.purpose,
                }
            ),
        }
    )
    now = datetime.now(UTC)
    opening = InputRequest(
        id=uuid4(),
        tenant_id=task.tenant_id,
        task_id=task.id,
        round=1,
        schema=schema.model_dump(mode="json"),
        baseline_input_digest=task.input_digest,
        assignee_principal_id=accepted.subject.principal_id,
        close_reason="provided",
        closed_at=now,
        deadline_at=now + timedelta(seconds=30),
    )
    revision = InputRevision(
        id=uuid4(),
        tenant_id=task.tenant_id,
        task_id=task.id,
        request_id=opening.id,
        round=1,
        revision=1,
        submitted_by=opening.assignee_principal_id,
        values=values.model_dump(mode="json"),
        input_digest=digest,
    )
    f.rows[InputRequest], f.rows[InputRevision] = [opening], [revision]
    f.rows[InputRevisionArtifact] = [
        InputRevisionArtifact(
            tenant_id=task.tenant_id,
            input_revision_id=revision.id,
            artifact_id=ref.artifact_id,
            artifact_version=ref.artifact_version,
        )
    ]
    f.rows[Artifact].append(
        Artifact(
            id=ref.artifact_id,
            tenant_id=task.tenant_id,
            workspace_id=task.workspace_id,
            status="active",
        )
    )
    f.rows[ArtifactVersion].append(
        ArtifactVersion(
            tenant_id=task.tenant_id,
            artifact_id=ref.artifact_id,
            version=1,
            checksum=ref.checksum,
            size_bytes=fixture.byte_length,
            media_type=fixture.media_type,
            storage_status="available",
            scan_status="clean",
        )
    )
    connector = AssetVersionContract(
        kind="connector", scope=scope, object_id=uuid4(), version=1, checksum="a" * 64
    )
    environment = connector.model_copy(
        update={"kind": "connector_environment", "object_id": uuid4()}
    )
    source = SourceReadView(
        id=uuid4(),
        tenant_id=task.tenant_id,
        actor_id=f.subject.principal_id,
        operation_key="revision-source-test",
        connector=connector,
        environment=environment,
        input=DocumentReadInput(
            document_key=fixture.fixture_key,
            document_version=fixture.version,
            expected_checksum=fixture.checksum,
        ),
        request_checksum="b" * 64,
        response_checksum="c" * 64,
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        media_type=fixture.media_type,
        size_bytes=fixture.byte_length,
        data_time=now,
        observed_at=now,
    )
    f.rows[ConnectorSourceRead] = [
        ConnectorSourceRead(
            id=source.id,
            tenant_id=task.tenant_id,
            actor_id=source.actor_id,
            connector_id=connector.object_id,
            connector_version=1,
            environment_id=environment.object_id,
            environment_version=1,
            operation_key=source.operation_key,
            request_checksum=source.request_checksum,
            response_checksum=source.response_checksum,
            observed_at=source.observed_at,
            snapshot=source.model_dump(mode="json"),
        )
    ]
    evidence = Evidence(
        id=uuid4(),
        tenant_id=task.tenant_id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        actor_id=source.actor_id,
        source_kind="connector_diagnostic_read",
        checksum=ref.checksum,
        verification_status="verified",
        verification_details={"source_read_id": str(source.id)},
    )
    link = ArtifactEvidenceLink(
        id=uuid4(),
        tenant_id=task.tenant_id,
        artifact_id=ref.artifact_id,
        artifact_version=1,
        evidence_id=evidence.id,
        relation_type="source",
        status="active",
    )
    f.rows[Evidence], f.rows[ArtifactEvidenceLink] = [evidence], [link]
    f.rows[ConnectorSourceRegistration] = [
        ConnectorSourceRegistration(
            id=uuid4(),
            tenant_id=task.tenant_id,
            actor_id=source.actor_id,
            source_read_id=source.id,
            artifact_id=ref.artifact_id,
            artifact_version=1,
            checksum=ref.checksum,
            evidence_id=evidence.id,
            link_id=link.id,
            created_at=now,
        )
    ]
    facts = TaskModelInputRevisions(
        model_request_hash(request),
        payload_checksum(request.context.model_dump(mode="json")),
        (
            TaskModelInputRevision(
                revision.id,
                opening.id,
                1,
                digest,
                schema,
                values,
                submitted_by=revision.submitted_by,
            ),
        ),
        accepted_artifacts=(ref,),
    )
    assert initial.source_bindings and facts.payload(request)
    return f, request, facts


async def test_actual_accepted_extra_maps_document_identity_and_preserves_initial() -> None:
    f, request, facts = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(f))
    result = await module.attach_evaluation_revision_sources(
        cast(AsyncSession, f), request, initial, facts
    )
    assert result.source_bindings == initial.source_bindings
    assert result.content == initial.content and initial.revision_sources is None
    assert result.revision_sources is not None
    assert result.revision_sources.source_bindings == (
        EvaluationRequestSourceBinding(
            source=next(
                p.fixture.reference()
                for p in approved_model_payloads()
                if p.fixture is not None and p.fixture.fixture_key == "delivery.claim"
            ),
            artifact=request.input_references[-1],
        ),
    )
    # delivery.claim shares bytes with delivery.receipt; the stored document key wins.
    assert result.revision_sources.source_bindings[0].source.fixture_key == "delivery.claim"
    assert result.revision_sources.revisions_checksum == payload_checksum(facts.payload(request))


@pytest.mark.parametrize(
    "change",
    [
        "links",
        "request_task",
        "revision_task",
        "unaccepted",
        "submitter",
        "digest",
        "context_digest",
        "wrong_scope",
        "artifact_scope",
        "artifact_sha",
        "version",
        "source_missing",
        "source_key",
        "source_version",
        "source_sha",
        "source_tenant",
        "evidence",
        "revoked_link",
        "registration",
        "missing_fact",
        "forged_fact",
        "unlinked_ref",
        "extra_fact",
        "duplicate_fact",
        "reordered_initial",
    ],
)
async def test_extra_sources_reject_unaccepted_wrong_scope_or_forged_prefix(change: str) -> None:
    f, request, facts = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(f))
    if change == "links":
        f.rows[InputRevisionArtifact] = []
    elif change in {"request_task", "revision_task"}:
        f.rows[InputRequest if change == "request_task" else InputRevision][0].task_id = uuid4()
    elif change == "unaccepted":
        f.rows[InputRequest][0].close_reason = None
    elif change == "submitter":
        f.rows[InputRevision][0].submitted_by = uuid4()
    elif change == "digest":
        f.rows[InputRevision][0].input_digest = "a" * 64
    elif change == "context_digest":
        request = request.model_copy(
            update={"context": request.context.model_copy(update={"input_digest": "a" * 64})}
        )
    elif change == "wrong_scope":
        request = request.model_copy(
            update={
                "context": request.context.model_copy(
                    update={
                        "scope": request.context.scope.model_copy(update={"workspace_id": uuid4()})
                    }
                )
            }
        )
    elif change == "artifact_scope":
        f.rows[Artifact][-1].workspace_id = uuid4()
    elif change == "artifact_sha":
        f.rows[ArtifactVersion][-1].checksum = "a" * 64
    elif change == "version":
        f.rows[ArtifactVersion][-1].version = 2
    elif change == "source_missing":
        f.rows[ConnectorSourceRead] = []
    elif change in {"source_key", "source_version", "source_sha"}:
        row = f.rows[ConnectorSourceRead][0]
        changes: dict[str, dict[str, object]] = {
            "source_key": {"document_key": "arbitrary.customer.data"},
            "source_version": {"document_version": 2},
            "source_sha": {"expected_checksum": "a" * 64},
        }
        row.snapshot["input"] = {
            **cast(dict[str, object], row.snapshot["input"]),
            **changes[change],
        }
    elif change == "source_tenant":
        f.rows[ConnectorSourceRead][0].tenant_id = uuid4()
    elif change == "evidence":
        f.rows[Evidence][0].verification_status = "failed"
    elif change == "revoked_link":
        f.rows[ArtifactEvidenceLink][0].status = "revoked"
    elif change == "registration":
        f.rows[ConnectorSourceRegistration] = []
    elif change == "missing_fact":
        pass
    elif change == "forged_fact":
        facts = replace(facts, revisions=(replace(facts.revisions[0], revision_id=uuid4()),))
    elif change in {"unlinked_ref", "extra_fact", "duplicate_fact"}:
        ref = request.input_references[-1]
        facts = replace(
            facts,
            accepted_artifacts={
                "unlinked_ref": (),
                "extra_fact": (ref, request.input_references[0]),
                "duplicate_fact": (ref, ref),
            }[change],
        )
    else:
        refs = request.input_references
        request = request.model_copy(update={"input_references": (refs[1], refs[0], *refs[2:])})
    with pytest.raises((InvalidMutation, ResourceConflict)):
        await module.attach_evaluation_revision_sources(
            cast(AsyncSession, f), request, initial, None if change == "missing_fact" else facts
        )


async def test_no_new_source_is_identity_preserving_and_does_no_sql() -> None:
    f, request, _ = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(f))
    request = request.model_copy(update={"input_references": request.input_references[:-1]})
    assert (
        await module.attach_evaluation_revision_sources(
            cast(AsyncSession, object()), request, initial, None
        )
        is initial
    )
    assert (
        await module.evaluation_revision_source_bindings(
            cast(AsyncSession, object()), request, initial
        )
        == ()
    )


async def test_exporter_resolves_extra_identity_before_revision_authorization_without_marker() -> (
    None
):
    f, request, _ = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(f))
    payload = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None and p.fixture.fixture_key == "delivery.claim"
    )
    source = ArtifactDownload(
        "untrusted-label",
        payload.media_type,
        payload.checksum,
        len(payload.content),
        payload.content,
    )
    classified = classify_model_input(source)
    assert classified.fixture is not None
    assert classified.fixture.fixture_key == "delivery.receipt"
    exporter = object.__new__(SqlModelInputExportProof)
    actual = await exporter._source_fixture(
        cast(AsyncSession, f),
        request,
        f.selected_task,
        request.input_references[-1],
        source,
        classified.fixture,
    )
    assert actual.fixture_key == "delivery.claim"
    assert initial.revision_sources is None


@pytest.mark.parametrize("historical", [False, True])
async def test_historical_source_keeps_exact_lineage_and_active_storage(historical: bool) -> None:
    f, request, facts = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(f))
    f.rows[Artifact][-1].status = "disabled"
    if historical:
        actual = await module.attach_evaluation_revision_sources(
            cast(AsyncSession, f), request, initial, facts, historical=True
        )
        assert actual.revision_sources is not None
    else:
        with pytest.raises(InvalidMutation, match="unavailable"):
            await module.attach_evaluation_revision_sources(
                cast(AsyncSession, f), request, initial, facts
            )


async def test_task_resume_preparation_validates_real_added_fixture_without_exporting() -> None:
    f, request, facts = await revision_graph()
    preparer = object.__new__(SqlTaskAgentPreparer)
    before = {kind: len(rows) for kind, rows in f.rows.items()}
    await preparer._revision_sources(cast(AsyncSession, f), f.selected_task, request, facts)
    assert before == {kind: len(rows) for kind, rows in f.rows.items()}
    f.rows[ConnectorSourceRegistration] = []
    with pytest.raises(InvalidMutation, match="lineage"):
        await preparer._revision_sources(cast(AsyncSession, f), f.selected_task, request, facts)


@pytest.mark.parametrize("stage", ["prepare", "send"])
@pytest.mark.parametrize("reader_denied", [False, True])
async def test_current_composition_attaches_after_exports_and_verified_reader(
    monkeypatch: pytest.MonkeyPatch, stage: str, reader_denied: bool
) -> None:
    """Only port forwarding/order here; the SQL authority and byte checks are tested above."""
    from gridcrew_application.model_messages import ModelMessageComposer
    from gridcrew_persistence import model_preparation, model_send_preparation
    from gridcrew_persistence.task_input_revisions import ModelInputRevisionReader

    from packages.py.persistence.tests.test_model_preparation import Harness as PreparationHarness
    from packages.py.persistence.tests.test_model_send_preparation import Harness as SendingHarness

    f: Any = PreparationHarness() if stage == "prepare" else SendingHarness()
    messages = f.m if stage == "prepare" else f.messages
    request = f.semantic if stage == "prepare" else f.request
    target_module = model_preparation if stage == "prepare" else model_send_preparation
    graph, _, _ = await revision_graph()
    initial = cast(ApprovedModelPayload, await approved(graph))
    attached = replace(initial, case_goal="forwarded accepted revision metadata")

    async def classify(*_: object) -> ApprovedModelPayload:
        return initial

    async def read(*_: object) -> None:
        assert f.events.count("export") == len(request.input_references)
        f.events.append("verified-prefix")
        if reader_denied:
            raise InvalidMutation("Current accepted prefix authorization denied")

    async def attach(
        _session: object, actual: object, payload: object, facts: object
    ) -> ApprovedModelPayload:
        assert actual is request and payload is initial and facts is None
        assert f.events[-1] == "verified-prefix"
        f.events.append("attach")
        return attached

    def compose(*_: object, **options: object) -> bytes:
        assert options["approved_case_input"] is attached
        assert f.events[-1] == "attach"
        f.events.append("compose")
        return b"port-forwarding-only"

    monkeypatch.setattr(
        target_module, "has_explicit_request_profile", lambda item: item is messages.sources[0]
    )
    monkeypatch.setattr(target_module, "classify_task_model_input", classify)
    monkeypatch.setattr(target_module, "attach_evaluation_revision_sources", attach)
    f.preparer._revisions = cast(ModelInputRevisionReader, SimpleNamespace(read=read))
    composer = cast(ModelMessageComposer, SimpleNamespace(compose=compose))

    async def run() -> bytes:
        if stage == "prepare":
            return cast(
                bytes,
                await f.preparer._messages(
                    cast(AsyncSession, f), request, f.grant, composer=composer
                ),
            )
        _, raw = await f.preparer._compose(request, f.claim, composer=composer)
        return cast(bytes, raw)

    if reader_denied:
        with pytest.raises(InvalidMutation, match="prefix authorization"):
            await run()
        assert "attach" not in f.events and "compose" not in f.events
    else:
        assert await run() == b"port-forwarding-only"
        assert f.events[-3:] == ["verified-prefix", "attach", "compose"]
