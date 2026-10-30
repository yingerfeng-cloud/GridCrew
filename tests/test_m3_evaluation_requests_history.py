"""V2 capture and independent history algorithms over explicit SQL/blob/provider test ports."""

import json
from dataclasses import replace
from importlib.resources import files
from typing import Any
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import (
    input_recheck_verifier_checksum,
    observe_input_boundary,
)
from gridcrew_application.evaluation_message_sources import message_reconstruction_verifier_checksum
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    case_input_payload_v2,
    classify_model_input,
)
from gridcrew_application.model_messages import ModelMessageComposer, acceptance_prompt_definition
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestSourceBinding,
    request_manifest_cases,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_model_inputs import _v2_case_reference

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.test_m3_typed_decision_model_view import v9_fixture


def v2_fixture() -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture = v9_fixture()
    m = fixture.m
    original = classify_model_input(m.sources[0])
    case = next(case for case in evaluation_preset().cases if case.case_id == original.case_id)
    manifest = synthetic_request_manifest()
    bound = bind_case_request(
        manifest,
        EvaluationRequestBinding(
            dataset_id=UUID(int=901),
            dataset_version=2,
            dataset_checksum="a" * 64,
            request_manifest_checksum=request_manifest_checksum(manifest),
            case_id=case.case_id,
        ),
    )
    approved = case_input_payload_v2(
        case,
        bound_request=bound,
        source_bindings=tuple(
            EvaluationRequestSourceBinding(source=source, artifact=reference)
            for source, reference in zip(
                case.input_fixture_references, m.references[1:], strict=True
            )
        ),
    )
    m.sources = (
        ArtifactDownload(
            "test-v2-request",
            approved.media_type,
            approved.checksum,
            len(approved.content),
            approved.content,
        ),
        *m.sources[1:],
    )
    m.references = (
        m.references[0].model_copy(update={"checksum": approved.checksum}),
        *m.references[1:],
    )
    snapshot = m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=10)}
    )
    m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.rebind()
    return fixture, approved


def compose(fixture: DecisionFixture, approved: ApprovedModelPayload) -> bytes:
    m = fixture.m
    return m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        context_profile="gridcrew.model.acceptance-context.v4",
        approved_case_input=approved,
    )


def test_v2_independent_boundary_needs_explicit_immutable_request_authority() -> None:
    fixture, approved = v2_fixture()
    assert approved.case_id is not None
    raw = compose(fixture, approved)
    observed = observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert not observed.violations
    assert observed.verification == "source_metadata_verified"
    assert approved.checksum in (observed.metadata_source_checksums or ())
    without_authority = observe_input_boundary(
        fixture.m.request, raw, approved.case_id, estimated_contexts_enabled=True
    )
    assert without_authority.violations and without_authority.verification == "violation_observed"
    assert _v2_case_reference(fixture.m.request, raw) == fixture.m.references[0]
    frames = json.loads(raw)
    user = json.loads(frames[1]["content"])
    assert isinstance(user["task_request"], dict)
    user["task_request"]["unexpected_input"] = "not-in-the-bound-original"
    frames[1]["content"] = json.dumps(user)
    altered = json.dumps(frames).encode()
    assert observe_input_boundary(
        fixture.m.request,
        altered,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    ).violations


@pytest.mark.parametrize("change", ["duplicate_ref", "missing_ref"])
def test_original_v2_request_requires_its_unique_actual_artifact_reference(change: str) -> None:
    fixture, approved = v2_fixture()
    raw = compose(fixture, approved)
    reference = fixture.m.references[0]
    request = fixture.m.request.model_copy(
        update={
            "input_references": (
                (reference, reference.model_copy(update={"artifact_id": UUID(int=909)}))
                if change == "duplicate_ref"
                else fixture.m.references[1:]
            )
        }
    )
    with pytest.raises(InvalidMutation, match="unique original Artifact"):
        _v2_case_reference(request, raw)


@pytest.mark.parametrize("fault", ["missing", "artifact", "document"])
def test_v2_source_identity_cannot_be_guessed_by_equal_checksum(fault: str) -> None:
    fixture, approved = v2_fixture()
    messages = compose(fixture, approved)
    binding = approved.source_bindings[0]
    if fault == "missing":
        changed = replace(approved, source_bindings=())
    elif fault == "artifact":
        changed = replace(
            approved,
            source_bindings=(
                binding.model_copy(
                    update={
                        "artifact": binding.artifact.model_copy(
                            update={"artifact_id": UUID(int=988)}
                        )
                    }
                ),
            ),
        )
    else:
        changed = replace(
            approved,
            source_bindings=(
                binding.model_copy(
                    update={
                        "source": binding.source.model_copy(
                            update={"fixture_key": "other.equal_bytes_source"}
                        )
                    }
                ),
            ),
        )
    with pytest.raises(InvalidMutation):
        compose(fixture, changed)
    assert approved.case_id is not None
    boundary = observe_input_boundary(
        fixture.m.request,
        messages,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=changed,
    )
    assert boundary.violations


def test_v2_bound_document_survives_equal_byte_corpus_ambiguity_without_changing_v1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application.model_input_exports import approved_model_payloads

    fixture, approved = v2_fixture()
    payloads = approved_model_payloads()
    source = next(
        payload
        for payload in payloads
        if payload.fixture is not None
        and payload.fixture.reference() == approved.source_bindings[0].source
    )
    assert source.fixture is not None
    alias = replace(
        source, fixture=source.fixture.model_copy(update={"fixture_key": "same.bytes.other_source"})
    )
    monkeypatch.setattr(
        "gridcrew_application.model_messages.approved_model_payloads", lambda: (*payloads, alias)
    )
    monkeypatch.setattr(
        "gridcrew_application.evaluation_input_rechecks.approved_model_payloads",
        lambda: (*payloads, alias),
    )
    raw = compose(fixture, approved)
    user = json.loads(json.loads(raw)[1]["content"])
    assert user["sources"][0]["artifact"] == approved.source_bindings[0].artifact.model_dump(
        mode="json"
    )
    assert (
        user["sources"][0]["document"]["document_key"]
        == approved.source_bindings[0].source.fixture_key
    )
    assert approved.case_id is not None
    assert not observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    ).violations
    # The original v1-input branch retains its previous ambiguity behavior.
    legacy = v9_fixture()
    legacy_raw = legacy.m.composer.compose(
        legacy.m.request, legacy.m.release, legacy.m.prompt, legacy.m.sources
    )
    assert "document" not in json.loads(json.loads(legacy_raw)[1]["content"])["sources"][0]


@pytest.mark.parametrize(
    "fault", ["missing", "extra", "old_view", "sample_key", "manifest", "index"]
)
def test_metadata_v2_rechecks_the_exact_requested_manifest_not_only_legal_shape(fault: str) -> None:
    fixture, approved = v2_fixture()
    frames = json.loads(compose(fixture, approved))
    user = json.loads(frames[1]["content"])
    source = user["sources"][0]
    assert approved.request_manifest is not None
    wanted = next(
        c
        for c in request_manifest_cases(approved.request_manifest)
        if c.case_id == approved.case_id
    ).requests[0]
    assert source["source_view"] == "gridcrew.model.inspection-metadata.v2"
    assert source["requested_locators"] == list(wanted.locators)
    assert "fact_locators" not in source
    if fault == "missing":
        source["requested_locators"] = source["requested_locators"][:-1]
    elif fault == "extra":
        source["requested_locators"].append("legal_but_not_requested")
    elif fault == "old_view":
        source["source_view"] = "gridcrew.model.inspection-metadata.v1"
    elif fault == "sample_key":
        source["fact_locators"] = source["requested_locators"]
    else:
        request = user["task_request"]
        if fault == "manifest":
            request["request_manifest_checksum"] = "f" * 64
        else:
            request["requests"] = [{"source_index": 1}]
    frames[1]["content"] = json.dumps(user)
    assert approved.case_id is not None
    observed = observe_input_boundary(
        fixture.m.request,
        json.dumps(frames).encode(),
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert observed.violations and observed.verification == "violation_observed"


async def collected_v2(
    monkeypatch: pytest.MonkeyPatch, *, repair: bool
) -> tuple[
    EvaluationMessageFixture,
    dict[str, ApprovedModelPayload],
    list[tuple[bool, PayloadReference]],
    dict[str, str],
]:
    approved: dict[str, ApprovedModelPayload] = {}
    reads: list[tuple[bool, PayloadReference]] = []
    state = {"authority": "valid"}

    # Match DecisionFixture's Task window; a 60-second default leaves less than
    # the required 60-second transport window as soon as preparation runs.
    def fixture(*, automatic_seconds: int = 300) -> DecisionFixture:
        value, payload = v2_fixture()
        if value.m.automatic_seconds != automatic_seconds:
            value.m.automatic_seconds = automatic_seconds
            value.rebind()
        approved["value"] = payload
        return value

    async def resolver(
        session: Any,
        tenant: UUID,
        task_id: UUID,
        reference: PayloadReference,
        *,
        historical: bool = False,
    ) -> ApprovedModelPayload | None:
        payload = approved["value"]
        assert tenant.int and task_id.int and reference.checksum == payload.checksum
        reads.append((historical, reference))
        if state["authority"] == "missing":
            return None
        if state["authority"] == "wrong":
            raise InvalidMutation("Wrong original Dataset version")
        if state["authority"] == "changed" and len(reads) > 1:
            assert payload.request_binding is not None
            return replace(
                payload,
                request_binding=payload.request_binding.model_copy(
                    update={"dataset_checksum": "b" * 64}
                ),
            )
        return payload

    monkeypatch.setattr("tests.fixtures.m3_agent_evidence_store.DecisionFixture", fixture)
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_model_sources.approved_evaluation_request", resolver
    )
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", resolver
    )
    original = ModelMessageComposer.compose

    def initial_capture(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
        # Only initial capture uses this explicit input-preparation port. The
        # later reader must propagate its independently resolved approval itself.
        kwargs["approved_case_input"] = approved["value"]
        return original(self, *args, **kwargs)

    with pytest.MonkeyPatch.context() as capture:
        capture.setattr(ModelMessageComposer, "compose", initial_capture)
        value = await EvaluationMessageFixture.create_messages(
            monkeypatch, estimated_inputs=True, repair=repair
        )
    reads.clear()
    value.reader._observe_input_boundaries = True
    return value, approved, reads, state


@pytest.mark.parametrize("repair", [False, True])
async def test_v2_original_and_repair_reconstruct_exactly_from_independent_request_binding(
    monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    fixture, _, reads, _ = await collected_v2(monkeypatch, repair=repair)
    before = (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )
    fixture.deny_authority = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(
        message.verification == "reconstructed_exact" for message in result.message_sources.messages
    )
    boundaries = [
        attempt.input.boundary
        for call in result.models.calls
        for attempt in call.attempts
        if attempt.input is not None
    ]
    assert boundaries and all(
        boundary is not None and not boundary.violations for boundary in boundaries
    )
    assert reads and all(historical for historical, _ in reads)
    assert before == (
        fixture.posts,
        len(fixture.audit),
        fixture.blobs.writes,
        len(fixture.evidence),
        len(fixture.receipts),
    )


@pytest.mark.parametrize("fault", ["missing", "wrong"])
async def test_v2_missing_or_wrong_dataset_authority_never_claims_history_verified(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = fault
    before = fixture.posts, fixture.blobs.writes
    with pytest.raises(InvalidMutation):
        await fixture.read_decisions()
    assert before == (fixture.posts, fixture.blobs.writes)


async def test_v2_input_boundary_rechecks_immutable_dataset_binding_after_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, _, _, state = await collected_v2(monkeypatch, repair=False)
    state["authority"] = "changed"
    before = fixture.posts, fixture.blobs.writes
    with pytest.raises(InvalidMutation, match="binding changed"):
        await fixture.read_decisions()
    assert before == (fixture.posts, fixture.blobs.writes)


async def test_legacy_capture_and_rebuild_never_invoke_the_v2_dataset_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Legacy inputs must not query a v2 Dataset binding")

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_model_sources.approved_evaluation_request", forbidden
    )
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", forbidden
    )
    fixture = await EvaluationMessageFixture.create_messages(
        monkeypatch, estimated_inputs=True, repair=True
    )
    fixture.reader._observe_input_boundaries = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None
    assert all(
        message.verification == "reconstructed_exact" for message in result.message_sources.messages
    )


@pytest.mark.parametrize(
    "package,name",
    [
        ("gridcrew_application", "evaluation_request_inputs.py"),
        ("gridcrew_application", "evaluation_dataset_inputs.py"),
        ("gridcrew_application", "evaluation_resources/synthetic_requests_v1.json"),
        ("gridcrew_contracts", "evaluation_requests.py"),
        ("gridcrew_persistence", "evaluation_request_inputs.py"),
    ],
)
def test_each_new_authoritative_source_changes_both_verifier_pins(
    monkeypatch: pytest.MonkeyPatch, package: str, name: str
) -> None:
    before = input_recheck_verifier_checksum(), message_reconstruction_verifier_checksum()

    class ChangedFile:
        def __init__(self, raw: bytes) -> None:
            self.raw = raw

        def read_bytes(self) -> bytes:
            return self.raw + b"\nprivate-test-source-change"

    class Package:
        def __init__(self, selected: str) -> None:
            self.selected = selected

        def joinpath(self, path: str) -> Any:
            original = files(self.selected).joinpath(path)
            return (
                ChangedFile(original.read_bytes())
                if (self.selected, path) == (package, name)
                else original
            )

    monkeypatch.setattr("gridcrew_application.evaluation_input_rechecks.files", Package)
    monkeypatch.setattr("gridcrew_application.evaluation_message_sources.files", Package)
    assert input_recheck_verifier_checksum() != before[0]
    assert message_reconstruction_verifier_checksum() != before[1]
