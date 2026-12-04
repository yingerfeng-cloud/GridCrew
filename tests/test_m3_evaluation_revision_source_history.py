"""Accepted source history over actual revision readers and explicit SQL/blob ports."""

import hashlib
import json
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationService, InvalidMutation
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_input_exports import ApprovedModelPayload, approved_model_payloads
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_models import (
    HistoricalEstimatedModelInput,
    HistoricalModelAttempt,
)
from gridcrew_contracts.evaluation_native import NativeResumeFact
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest, TokenUsage
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.evaluation_request_inputs import attach_evaluation_revision_sources
from gridcrew_persistence.historical_model_revisions import (
    HistoricalModelRevisions,
    HistoricalRevisionFacts,
)
from gridcrew_persistence.models import InputRequest, InputRevision, InputRevisionArtifact
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_historical_revisions import HistoricalRevisionProbe, revision_probe
from tests.fixtures.m3_task_input_revisions import InputRevisionFixture
from tests.fixtures.m3_task_input_values import Rows
from tests.test_m3_evaluation_requests_history import collected_v2, v2_fixture


class HistorySession:
    """SQL port preserving the exact accepted rows, links and original command receipts."""

    def __init__(self, probe: HistoricalRevisionProbe) -> None:
        self.probe = probe

    async def scalar(self, query: Any) -> Any:
        return await self.probe.fixture.scalar(query)

    async def scalars(self, query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in {InputRequest, InputRevision, InputRevisionArtifact}:
            rows = self.probe.fixture.rows.get(model, [])
            if model is not InputRevisionArtifact:
                rows = [
                    row for row in rows if row.round < self.probe.request.context.input_revision
                ]
            return Rows(sorted(rows, key=lambda row: getattr(row, "round", 0)))
        return await self.probe.fixture.scalars(query)

    async def get(self, model: type[Any], identity: Any, **kwargs: Any) -> Any:
        return await self.probe.fixture.get(model, identity)


@dataclass
class SourceHistory:
    probe: HistoricalRevisionProbe
    approved: ApprovedModelPayload
    added: PayloadReference
    source: ArtifactDownload
    bindings_read: list[tuple[PayloadReference, bool]]

    @property
    def request(self) -> ModelCallRequest:
        return self.probe.request

    async def facts(self) -> HistoricalRevisionFacts:
        p = self.probe
        return await HistoricalModelRevisions(AuthorizationService(p.rights, p.rights)).read(
            p.session, p.subject, p.request, p.native, p.sent_at
        )

    async def resolve(self) -> ApprovedModelPayload:
        revisions = await self.facts()
        return await attach_evaluation_revision_sources(
            self.probe.session,
            self.request,
            self.approved,
            revisions.revisions,
            historical=True,
        )


async def source_history(monkeypatch: pytest.MonkeyPatch) -> SourceHistory:
    approved: dict[str, ApprovedModelPayload] = {}
    identity = uuid4()
    additional = next(
        payload
        for payload in approved_model_payloads()
        if payload.fixture is not None and payload.fixture.fixture_key == "delivery.claim"
    )
    assert additional.fixture is not None
    ref = PayloadReference(artifact_id=identity, artifact_version=1, checksum=additional.checksum)
    source = ArtifactDownload(
        "accepted-input",
        additional.media_type,
        additional.checksum,
        len(additional.content),
        additional.content,
    )

    def factory() -> DecisionFixture:
        fixture, payload = v2_fixture()
        approved["value"] = payload
        fixture.decision["identity"] = decision_identity(fixture.m.request).model_dump(mode="json")
        for step in fixture.decision["plan"]:
            arguments = json.loads(step["arguments_json"])
            if "publication_key" in arguments:
                arguments["publication_key"] = "task." + fixture.m.request.context.owner_id.hex
                step["arguments_json"] = json.dumps(arguments)
        request_input = fixture.request_input

        def request_artifact(*parameters: str, step_key: str = "verify") -> None:
            request_input(*parameters, step_key=step_key)
            fixture.decision["semantics"].update(
                logical_skill_key=None, missing_input_keys=["artifact_reference"]
            )

        monkeypatch.setattr(fixture, "request_input", request_artifact)
        return fixture

    versions, download = DecisionFixture.list_versions, DecisionFixture.download

    async def read_versions(self: DecisionFixture, subject: object, artifact_id: UUID) -> Any:
        if artifact_id != identity:
            return await versions(self, subject, artifact_id)
        return (
            SimpleNamespace(
                version=1,
                checksum=ref.checksum,
                size_bytes=source.size_bytes,
                media_type=source.media_type,
                storage_status="available",
                scan_status="clean",
            ),
        )

    async def read_content(
        self: DecisionFixture, subject: object, artifact_id: UUID, version: int
    ) -> Any:
        if artifact_id == identity:
            assert version == 1
            return source
        return await download(self, subject, artifact_id, version)

    initialize = InputRevisionFixture.initialize

    async def accepted(self: InputRevisionFixture, *parameters: str) -> InputRevisionFixture:
        await initialize(self, "artifact")
        self.inputs = self.inputs.model_copy(
            update={"input_references": (*self.inputs.input_references, ref)}
        )
        return self

    monkeypatch.setattr("tests.fixtures.m3_task_input_values.DecisionFixture", factory)
    monkeypatch.setattr(DecisionFixture, "list_versions", read_versions)
    monkeypatch.setattr(DecisionFixture, "download", read_content)
    monkeypatch.setattr(InputRevisionFixture, "artifact", property(lambda self: ref))
    monkeypatch.setattr(InputRevisionFixture, "initialize", accepted)
    probe = await revision_probe(monkeypatch, "parameter")
    probe.session = cast(AsyncSession, HistorySession(probe))
    # The native predecessor contains only immutable original inputs. The resumed
    # bootstrap carries the accepted addition and is independently validated below.
    run = probe.native.runs[0]
    activity = run.activities[0]
    fact = activity.fact
    assert isinstance(fact, NativeResumeFact)
    previous = fact.request.previous
    old_inputs = previous.inputs.model_copy(
        update={"input_references": previous.inputs.input_references[:-1]}
    )
    resume = fact.request.model_copy(
        update={"previous": previous.model_copy(update={"inputs": old_inputs})}
    )
    assert fact.result is not None
    resume.validate_bootstrap(fact.result)
    probe.native = probe.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": (
                            activity.model_copy(
                                update={
                                    "fact": fact.model_copy(
                                        update={
                                            "request": resume,
                                        }
                                    )
                                }
                            ),
                        ),
                    }
                ),
            )
        }
    )
    reads: list[tuple[PayloadReference, bool]] = []

    async def original_binding(
        session: Any,
        tenant: UUID,
        task_id: UUID,
        reference: PayloadReference,
        *,
        historical: bool = False,
    ) -> ApprovedModelPayload:
        assert session is probe.session
        assert (tenant, task_id, reference) == (
            probe.subject.tenant_id,
            probe.request.context.owner_id,
            probe.request.input_references[0],
        )
        assert historical is True
        return approved["value"]

    async def stored_lineage(
        session: Any,
        task: Any,
        reference: PayloadReference,
        *,
        historical: bool,
    ) -> Any:
        from gridcrew_contracts.evaluation_requests import EvaluationRequestSourceBinding

        assert session is probe.session and task.id == probe.request.context.owner_id
        assert reference == ref
        reads.append((reference, historical))
        assert additional.fixture is not None
        return EvaluationRequestSourceBinding(source=additional.fixture.reference(), artifact=ref)

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request",
        original_binding,
    )
    # Explicit connector-lineage port only; the real attach function still checks
    # Task, prefix schema/values/digests, ordered union and persisted Artifact links.
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs._revision_source_binding", stored_lineage
    )
    return SourceHistory(probe, approved["value"], ref, source, reads)


async def test_actual_accepted_history_attaches_only_the_reader_verified_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = await source_history(monkeypatch)
    facts = await history.facts()
    assert facts.revisions is not None
    assert facts.revisions.accepted_artifacts == (history.added,)
    approved = await history.resolve()
    assert approved.revision_sources is not None
    assert approved.source_bindings == history.approved.source_bindings
    assert approved.content == history.approved.content
    assert tuple(b.artifact for b in approved.revision_sources.source_bindings) == (history.added,)
    assert history.bindings_read and all(historical for _, historical in history.bindings_read)


async def composed(history: SourceHistory) -> tuple[bytes, ApprovedModelPayload]:
    facts = await history.facts()
    approved = await history.resolve()
    m = history.probe.fixture.d.m
    raw = m.composer.compose(
        history.request,
        m.release,
        m.prompt,
        (*m.sources, history.source),
        revisions=facts.revisions,
        context_profile="gridcrew.model.acceptance-context.v4",
        approved_case_input=approved,
    )
    return raw, approved


def stored_state(history: SourceHistory) -> tuple[object, ...]:
    f = history.probe.fixture
    return (
        tuple((kind.__name__, len(rows)) for kind, rows in f.rows.items()),
        json.dumps(f.task.input_manifest, sort_keys=True),
        f.task.input_digest,
        tuple(f.exports),
        tuple(
            (row.input_revision_id, row.artifact_id, row.artifact_version)
            for row in f.rows[InputRevisionArtifact]
        ),
    )


async def test_independent_history_resolver_preserves_initial_request_and_validates_added_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = await source_history(monkeypatch)
    raw, _ = await composed(history)
    before = stored_state(history)
    independently_resolved = await history.resolve()
    assert independently_resolved.case_id is not None
    boundary = observe_input_boundary(
        history.request,
        raw,
        independently_resolved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=independently_resolved,
    )
    assert not boundary.violations
    assert boundary.verification == "source_metadata_verified"
    user = json.loads(json.loads(raw)[1]["content"])
    assert user["sources"][-1]["artifact"] == history.added.model_dump(mode="json")
    assert user["sources"][-1]["document"]["document_key"] == "delivery.claim"
    assert user["sources"][-1]["requested_locators"] == []
    assert history.approved.content == independently_resolved.content
    assert history.approved.source_bindings == independently_resolved.source_bindings
    assert stored_state(history) == before
    assert set(history.probe.rights.actions) <= {"task:read", "approval:read"}


@pytest.mark.parametrize(
    "fault", ["missing", "request", "context", "prefix", "same_sha_id", "same_sha_version"]
)
async def test_wrong_revision_authority_never_validates_history_metadata(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    history = await source_history(monkeypatch)
    raw, approved = await composed(history)
    proof = approved.revision_sources
    assert proof is not None
    if fault == "missing":
        damaged = replace(approved, revision_sources=None)
    elif fault in {"request", "context", "prefix"}:
        changed = (
            replace(proof, request_hash="f" * 64)
            if fault == "request"
            else replace(proof, context_checksum="f" * 64)
            if fault == "context"
            else replace(proof, revisions_checksum="f" * 64)
        )
        damaged = replace(approved, revision_sources=changed)
    else:
        binding = proof.source_bindings[0]
        artifact = binding.artifact.model_copy(
            update={
                "artifact_id": uuid4(),
            }
            if fault == "same_sha_id"
            else {"artifact_version": 2}
        )
        assert artifact.checksum == history.added.checksum and artifact != history.added
        damaged = replace(
            approved,
            revision_sources=replace(
                proof, source_bindings=(binding.model_copy(update={"artifact": artifact}),)
            ),
        )
    facts = await history.facts()
    before = stored_state(history)
    m = history.probe.fixture.d.m
    with pytest.raises(InvalidMutation):
        m.composer.compose(
            history.request,
            m.release,
            m.prompt,
            (*m.sources, history.source),
            revisions=facts.revisions,
            approved_case_input=damaged,
        )
    assert approved.case_id is not None
    assert observe_input_boundary(
        history.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=damaged,
    ).violations
    assert stored_state(history) == before


@pytest.mark.parametrize("fault", ["missing", "wrong_task", "wrong_digest", "missing_artifact"])
async def test_sql_attachment_requires_the_exact_independently_read_revision_prefix(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    history = await source_history(monkeypatch)
    facts = (await history.facts()).revisions
    assert facts is not None
    request = history.request
    if fault == "missing":
        facts = None
    elif fault == "missing_artifact":
        facts = replace(facts, accepted_artifacts=())
    else:
        key = "owner_id" if fault == "wrong_task" else "input_digest"
        context = request.context.model_copy(
            update={key: uuid4() if key == "owner_id" else "f" * 64}
        )
        semantic = ModelCallInputs.model_validate(
            {
                **request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"}),
                "context": context,
            }
        )
        request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=request.budget_reservation_id,
        )
    before = stored_state(history)
    with pytest.raises(InvalidMutation):
        await attach_evaluation_revision_sources(
            history.probe.session,
            request,
            history.approved,
            facts,
            historical=True,
        )
    assert stored_state(history) == before


@pytest.mark.parametrize("fault", ["link", "command", "native"])
async def test_actual_accepted_prefix_damage_cannot_be_replaced_by_a_source_profile(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from gridcrew_persistence.models import TaskCommand

    history = await source_history(monkeypatch)
    if fault == "link":
        history.probe.fixture.rows[InputRevisionArtifact].clear()
    elif fault == "command":
        history.probe.fixture.rows[TaskCommand][0].payload["input_request_checksum"] = "f" * 64
    else:
        run = history.probe.native.runs[0]
        history.probe.native = history.probe.native.model_copy(
            update={
                "runs": (run.model_copy(update={"activities": ()}),),
            }
        )
    before = stored_state(history)
    with pytest.raises(InvalidMutation):
        await history.resolve()
    assert not history.bindings_read
    assert stored_state(history) == before


async def test_complete_message_history_rebuild_uses_real_prefix_and_sql_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = await source_history(monkeypatch)
    raw, approved = await composed(history)
    p, m = history.probe, history.probe.fixture.d.m
    reader = object.__new__(SqlEvaluationMessageSources)
    reader._composer = m.composer
    reader._reference_composer = m.composer
    reader._estimated_inputs_enabled = True
    reader._prior_fault_inputs = None
    reader._revisions = HistoricalModelRevisions(AuthorizationService(p.rights, p.rights))
    values = dict(zip(history.request.input_references, (*m.sources, history.source), strict=True))
    artifacts = {
        ref.artifact_id: SimpleNamespace(
            tenant_id=p.subject.tenant_id,
            organization_id=p.request.context.scope.organization_id,
            workspace_id=p.request.context.scope.workspace_id,
        )
        for ref in values
    }

    async def artifact(subject: Any, identity: UUID) -> Any:
        return artifacts[identity]

    async def content(
        subject: Any, identity: UUID, version: int, **kwargs: Any
    ) -> ArtifactDownload:
        return cast(
            ArtifactDownload,
            next(
                value
                for ref, value in values.items()
                if (ref.artifact_id, ref.artifact_version) == (identity, version)
            ),
        )

    async def prompt(*args: Any) -> Any:
        return m.prompt

    async def release(*args: Any) -> Any:
        return m.release

    async def original(*args: Any) -> bytes:
        return raw

    reader._policies = cast(RuntimePolicyService, SimpleNamespace(get_version=prompt))
    reader._artifacts = cast(
        ArtifactService,
        SimpleNamespace(
            get_artifact=artifact,
            download_bounded=content,
        ),
    )
    # Immutable Release and captured-message bytes are explicit storage ports;
    # reconstruction, accepted SQL/native prefix and SQL attach all run unchanged.
    monkeypatch.setattr(reader, "_release", release)
    monkeypatch.setattr(reader, "_original", original)
    captured = HistoricalEstimatedModelInput(
        evidence_id=uuid4(),
        evidence_checksum="a" * 64,
        body_checksum="b" * 64,
        payload_checksum="c" * 64,
        messages_checksum=hashlib.sha256(raw).hexdigest(),
        captured_at=p.sent_at,
        estimated_input_tokens=1,
        estimator_profile="test.visible-input.v1",
        estimator_checksum="d" * 64,
        estimate_checksum="e" * 64,
        estimate_verifier_checksum="f" * 64,
        estimate_verification="recorded_not_recomputed",
    )
    attempt = HistoricalModelAttempt(
        number=1,
        fence=1,
        state="received",
        target_key="test.target",
        sent_at=p.sent_at,
        send_checksum="a" * 64,
        input=captured,
        observations=(),
        observation_status="unobserved",
        usage=TokenUsage(),
    )
    before = stored_state(history)
    result = await reader._one(
        p.session,
        p.subject,
        p.native,
        p.request,
        uuid4(),
        attempt,
        (),
        cast(Any, None),
    )
    assert result.verification == "reconstructed_exact"
    assert result.original_messages_checksum == result.reconstructed_messages_checksum
    assert result.basis_checksum is not None
    assert approved.revision_sources is not None
    assert len(history.bindings_read) >= 3  # capture plus independent rebuild and final recheck
    assert stored_state(history) == before


async def test_no_added_v2_history_keeps_legacy_capture_and_repair_without_revision_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, approved, _, _ = await collected_v2(monkeypatch, repair=True)
    assert approved["value"].revision_sources is None
    before = fixture.posts, fixture.blobs.writes, len(fixture.evidence), len(fixture.receipts)
    result = await fixture.read_decisions()
    assert result.message_sources is not None
    assert all(
        message.verification == "reconstructed_exact" for message in result.message_sources.messages
    )
    assert all(
        attempt.input is None
        or (attempt.input.boundary is not None and not attempt.input.boundary.violations)
        for call in result.models.calls
        for attempt in call.attempts
    )
    assert before == (
        fixture.posts,
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )
