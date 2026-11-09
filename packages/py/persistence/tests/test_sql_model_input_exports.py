"""Export gate composition with explicit SQL/policy/source doubles; no native or provider proof."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ArtifactRecord,
    AuthorizationDenied,
    InvalidMutation,
    WorkspaceRecord,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService, EvidenceRecord
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    synthetic_request_manifest,
)
from gridcrew_application.evaluation_sources import (
    EvaluationSourceProofStore,
    EvaluationSourceReader,
)
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    case_input_payload,
    case_input_payload_v2,
    classify_model_input,
)
from gridcrew_application.policy import Action, policy_checksum
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import SourceRegistrationView
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import model_input_exports as export_module
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_export_store import ExportPolicyFixture as Fixture


def bound_source_fixture(
    monkeypatch: pytest.MonkeyPatch, *, case_id: str = "delivery_review-N01"
) -> tuple[Fixture, ApprovedModelPayload, list[PayloadReference]]:
    """Isolate the SQL authority port; use actual frozen requests and the real lineage reader."""
    f = Fixture()
    preset = evaluation_preset()
    case = next(case for case in preset.cases if case.case_id == case_id)
    refs = tuple(
        PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=source.checksum)
        for source in case.input_fixture_references
    )
    approved = case_input_payload_v2(
        case,
        bound_request=bind_case_request(
            synthetic_request_manifest(),
            EvaluationRequestBinding(
                dataset_id=uuid4(),
                dataset_version=2,
                dataset_checksum="a" * 64,
                request_manifest_checksum=payload_checksum(
                    synthetic_request_manifest().model_dump(mode="json")
                ),
                case_id=case.case_id,
            ),
        ),
        source_bindings=tuple(
            EvaluationRequestSourceBinding(source=source, artifact=ref)
            for source, ref in zip(case.input_fixture_references, refs, strict=True)
        ),
    )
    goal = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=approved.checksum)
    manifest = TaskAgentInputManifest(
        purpose="evaluation",
        employee_id=uuid4(),
        execution_principal_id=f.subject.principal_id,
        evaluation_context_id=uuid4(),
        goal_input=goal,
        sources=refs,
    )
    f.task.goal, f.task.input_manifest = case.goal, manifest.model_dump(mode="json")
    f.request = f.request.model_copy(update={"input_references": (goal, *refs)})
    f.reference = refs[-1]
    fixture = next(
        value for value in preset.fixtures if value.reference() == case.input_fixture_references[-1]
    )
    f.source = ArtifactDownload(
        "untrusted-name",
        fixture.media_type,
        fixture.checksum,
        fixture.byte_length,
        fixture.content_utf8.encode(),
    )
    f.artifact = replace(f.artifact, id=f.reference.artifact_id)
    calls: list[PayloadReference] = []

    async def resolve_request(
        session: AsyncSession, tenant: UUID, task_id: UUID, reference: PayloadReference
    ) -> ApprovedModelPayload:
        assert session is cast(AsyncSession, f)
        assert (tenant, task_id, reference) == (f.tenant, f.task.id, goal)
        calls.append(reference)
        return approved

    monkeypatch.setattr(export_module, "approved_evaluation_request", resolve_request)
    install_real_lineage_reader(f, fixture.fixture_key, fixture.version)
    return f, approved, calls


def install_real_lineage_reader(f: Fixture, document_key: str, version: int) -> None:
    """Only external lookup ports are doubles; all source/registration checks run unchanged."""
    now = datetime.now(UTC)
    scope = AssetScopeContract(tenant_id=f.tenant)
    connector = AssetVersionContract(
        kind="connector", scope=scope, object_id=uuid4(), version=1, checksum="b" * 64
    )
    environment = connector.model_copy(
        update={"kind": "connector_environment", "object_id": uuid4()}
    )
    source = SourceReadView(
        id=uuid4(),
        tenant_id=f.tenant,
        actor_id=f.subject.principal_id,
        operation_key="software.actual-source-reader",
        connector=connector,
        environment=environment,
        input=DocumentReadInput(
            document_key=document_key,
            document_version=version,
            expected_checksum=f.reference.checksum,
        ),
        request_checksum="c" * 64,
        response_checksum="d" * 64,
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        media_type=cast(Literal["text/plain", "application/json"], f.source.media_type),
        size_bytes=f.source.size_bytes,
        data_time=now,
        observed_at=now,
    )
    assert f.registration_id is not None
    registration = SourceRegistrationView(
        id=f.registration_id,
        tenant_id=f.tenant,
        organization_id=f.organization,
        workspace_id=f.workspace_id,
        actor_id=f.subject.principal_id,
        source_read_id=source.id,
        artifact=f.reference,
        evidence_id=uuid4(),
        evidence_verification_status="verified",
        link_id=uuid4(),
        link_status="active",
        created_at=now,
    )

    async def get(_: UUID, identity: UUID) -> tuple[SourceRegistrationView, SourceReadView]:
        f.events.append("lineage")
        if f.denied == "source":
            raise AuthorizationDenied("Current source read denied")
        assert identity == f.registration_id
        return registration, source

    async def evidence(*_: object) -> EvidenceRecord:
        return EvidenceRecord(
            registration.evidence_id,
            f.tenant,
            f.organization,
            f.workspace_id,
            "connector_diagnostic_read",
            "software",
            None,
            None,
            now,
            f.source.checksum,
            "verified",
            {},
            1,
            f.subject.principal_id,
            "software",
            "a" * 32,
            now,
        )

    async def environment_version(*_: object) -> Any:
        return SimpleNamespace(
            snapshot=SimpleNamespace(
                definition=SimpleNamespace(connector=SimpleNamespace(reference=connector))
            )
        )

    ports = SimpleNamespace(get=get, get_version=environment_version)
    f.get_evidence = evidence  # type: ignore[attr-defined]
    f.proof._sources = EvaluationSourceReader(
        cast(EvaluationSourceProofStore, ports),
        cast(ArtifactService, f),
        cast(ConnectorEnvironmentService, ports),
    )


@pytest.mark.parametrize(
    "case_id", ["delivery_review-N01", "delivery_review-N06", "delivery_review-N09"]
)
async def test_bound_claim_uses_actual_document_identity_despite_equal_receipt_bytes(
    monkeypatch: pytest.MonkeyPatch, case_id: str
) -> None:
    f, approved, calls = bound_source_fixture(monkeypatch, case_id=case_id)
    # The old byte classifier is deliberately unchanged and picks the first fixture.
    classified = classify_model_input(f.source)
    assert classified.fixture is not None and classified.fixture.fixture_key == "delivery.receipt"
    assert approved.source_bindings[-1].source.fixture_key == "delivery.claim"
    assert len(evaluation_preset().fixtures) == 20
    await f.verify()
    assert calls == [f.request.input_references[0]] and f.events[-1] == "lineage"


async def test_bound_claim_cannot_use_receipt_lineage_with_the_same_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, _ = bound_source_fixture(monkeypatch)
    install_real_lineage_reader(f, "delivery.receipt", 1)
    with pytest.raises(InvalidMutation, match="lineage differs"):
        await f.verify()


async def test_bound_source_authority_is_resolved_again_for_each_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, calls = bound_source_fixture(monkeypatch)
    await f.verify()
    await f.verify()
    assert calls == [f.request.input_references[0]] * 2


async def test_bound_primary_request_remains_case_input_without_connector_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, approved, calls = bound_source_fixture(monkeypatch)
    f.reference = f.request.input_references[0]
    f.artifact = replace(f.artifact, id=f.reference.artifact_id)
    f.source = ArtifactDownload(
        "original", approved.media_type, approved.checksum, len(approved.content), approved.content
    )

    async def classify(*_: object) -> ApprovedModelPayload:
        return approved

    monkeypatch.setattr(export_module, "classify_task_model_input", classify)
    await f.verify()
    assert "lineage" not in f.events and not calls


async def test_nonlegacy_goal_with_malformed_task_manifest_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _, calls = bound_source_fixture(monkeypatch)
    f.task.input_manifest = {"goal_input": {"checksum": "f" * 64}}
    with pytest.raises(InvalidMutation, match="original Task input manifest"):
        await f.verify()
    assert "lineage" not in f.events and not calls


@pytest.mark.parametrize("damage", ["content", "checksum", "size", "media_type"])
async def test_bound_identity_does_not_allow_any_change_to_frozen_source_bytes(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f, _, calls = bound_source_fixture(monkeypatch)
    if damage == "content":
        f.source = replace(f.source, content=f.source.content + b" ")
    elif damage == "checksum":
        f.source = replace(f.source, checksum="f" * 64)
    elif damage == "size":
        f.source = replace(f.source, size_bytes=f.source.size_bytes + 1)
    else:
        f.source = replace(f.source, media_type="text/plain")
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert "lineage" not in f.events and not calls


@pytest.mark.parametrize("missing", [False, True])
async def test_v2_source_never_falls_back_when_primary_authority_is_missing_or_rejected(
    monkeypatch: pytest.MonkeyPatch,
    missing: bool,
) -> None:
    f, _, _ = bound_source_fixture(monkeypatch)

    async def reject(*_: object) -> None:
        if not missing:
            raise InvalidMutation("Original Dataset authority differs")

    monkeypatch.setattr(export_module, "approved_evaluation_request", reject)
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert "lineage" not in f.events


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "duplicate",
        "other_id",
        "other_version",
        "other_sha",
        "other_document",
        "other_document_version",
        "other_document_sha",
        "swapped",
        "missing_goal",
        "extra_source",
    ],
)
async def test_bound_source_requires_complete_exact_artifact_and_frozen_document_identity(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f, approved, _ = bound_source_fixture(monkeypatch)
    bindings = approved.source_bindings
    target = bindings[-1]
    if damage == "missing":
        bindings = ()
    elif damage == "duplicate":
        bindings = (target, target)
    elif damage in {"other_id", "other_version", "other_sha"}:
        field, value = {
            "other_id": ("artifact_id", uuid4()),
            "other_version": ("artifact_version", 2),
            "other_sha": ("checksum", "f" * 64),
        }[damage]
        bindings = (
            *bindings[:-1],
            target.model_copy(
                update={"artifact": target.artifact.model_copy(update={field: value})}
            ),
        )
    elif damage.startswith("other_document"):
        field, value = {
            "other_document": ("fixture_key", "unknown.same.bytes"),
            "other_document_version": ("version", 2),
            "other_document_sha": ("checksum", "f" * 64),
        }[damage]
        bindings = (
            *bindings[:-1],
            target.model_copy(update={"source": target.source.model_copy(update={field: value})}),
        )
    elif damage == "swapped":
        bindings = tuple(reversed(bindings))
    elif damage == "missing_goal":
        f.request = f.request.model_copy(
            update={"input_references": f.request.input_references[1:]}
        )
    else:
        f.request = f.request.model_copy(
            update={
                "input_references": (
                    *f.request.input_references,
                    f.reference.model_copy(update={"artifact_id": uuid4()}),
                )
            }
        )
    changed = replace(approved, source_bindings=bindings)

    async def resolve(*_: object) -> ApprovedModelPayload:
        return changed

    monkeypatch.setattr(export_module, "approved_evaluation_request", resolve)
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert "lineage" not in f.events


@pytest.mark.parametrize("denied", ["model_input:export", "data-policy", "source"])
async def test_bound_document_identity_never_overrides_current_export_or_source_permissions(
    monkeypatch: pytest.MonkeyPatch,
    denied: str,
) -> None:
    f, _, _ = bound_source_fixture(monkeypatch)
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.verify()


@pytest.mark.parametrize("manifest", [None, {}, "canonical_v1"])
async def test_legacy_source_export_adds_no_dataset_authority_queries(
    monkeypatch: pytest.MonkeyPatch,
    manifest: object,
) -> None:
    f = Fixture()
    if manifest == "canonical_v1":
        payload = case_input_payload(evaluation_preset().cases[0])
        manifest = {"goal_input": {"checksum": payload.checksum}}
    if manifest is not None:
        assert isinstance(manifest, dict)
        f.task.input_manifest = manifest

    async def never(*_: object) -> None:
        raise AssertionError("Legacy source export must not resolve a Dataset request")

    monkeypatch.setattr(export_module, "approved_evaluation_request", never)
    await f.verify()


async def test_frozen_source_requires_explicit_export_and_current_verified_lineage() -> None:
    f = Fixture()
    await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and f.events[-1] == "lineage"


async def test_input_revision_requires_same_current_frozen_export_policies() -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, uuid4())
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value
    assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    ["initial", "zero", "actor", "tenant", "release", "policy", "workspace", "selected", "revoked"],
)
async def test_revision_export_cannot_bypass_scope_or_selected_policies(change: str) -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    identity = uuid4()
    if change == "initial":
        request = f.request
    elif change == "zero":
        identity = UUID(int=0)
    elif change == "actor":
        request = request.model_copy(
            update={"context": request.context.model_copy(update={"actor_principal_id": uuid4()})}
        )
    elif change == "tenant":
        request = request.model_copy(
            update={
                "context": request.context.model_copy(
                    update={
                        "scope": request.context.scope.model_copy(update={"tenant_id": uuid4()})
                    }
                )
            }
        )
    elif change == "release":
        f.release.checksum = "e" * 64
    elif change == "policy":
        f.policy_status = "disabled"
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "selected":
        f.permission_row.actions = [Action.ARTIFACT_READ.value]
    else:
        f.denied = Action.MODEL_INPUT_EXPORT.value
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, identity)


async def test_frozen_case_input_checks_task_goal_without_claiming_connector_origin() -> None:
    f = Fixture(case_input=True)
    await f.verify()
    assert "lineage" not in f.events
    f.task.goal = "unapproved-replacement"
    with pytest.raises(InvalidMutation, match="different Task goal"):
        await f.verify()


@pytest.mark.parametrize("denied", ["model_input:export", "policy:read", "data-policy", "source"])
async def test_current_permission_revocation_is_not_overridden_by_fixed_versions(
    denied: str,
) -> None:
    f = Fixture()
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    if denied != "source":
        assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    [
        "release",
        "data_policy",
        "policy_sha",
        "workspace",
        "artifact",
        "lineage",
        "selected_export",
        "selected_deny",
    ],
)
async def test_changed_or_incomplete_scopes_policies_and_lineage_reject_export(change: str) -> None:
    f = Fixture()
    if change == "release":
        f.release.checksum = "f" * 64
    elif change == "data_policy":
        f.policy_status = "disabled"
    elif change == "policy_sha":
        f.policy_checksum = "f" * 64
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "artifact":
        f.artifact = ArtifactRecord(
            f.reference.artifact_id,
            f.tenant,
            f.organization,
            uuid4(),
            "other",
            "Other",
            "active",
            1,
            1,
        )
    elif change == "lineage":
        f.registration_id = None
    else:
        f.permission_row.effect = "deny" if change == "selected_deny" else "allow"
        f.permission_row.actions = (
            [Action.MODEL_INPUT_EXPORT.value]
            if change == "selected_deny"
            else [Action.ARTIFACT_DOWNLOAD.value]
        )
        # An immutable selected checksum cannot be reinterpreted as another action or effect.
        f.permission_row.checksum = policy_checksum(
            effect=f.permission_row.effect, actions=f.permission_row.actions, conditions={}
        )
    with pytest.raises(InvalidMutation):
        await f.verify()


def resign_selected_policy(f: Fixture, *, effect: str, conditions: dict[str, object]) -> None:
    """Construct a different internally consistent frozen fixture before evaluation."""
    import copy

    f.permission_row.effect, f.permission_row.conditions = effect, conditions
    f.permission_row.checksum = policy_checksum(
        effect=effect, actions=f.permission_row.actions, conditions=conditions
    )
    permission = f.permission.model_copy(update={"checksum": f.permission_row.checksum})
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"permission_policies": (permission,)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    f.policy_checksum = payload_checksum(f.policy.model_dump(mode="json"))
    body = copy.deepcopy(f.release.snapshot)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("kind") == "permission_policy":
                value["checksum"] = permission.checksum
            elif value.get("kind") == "data_scope_policy":
                value["checksum"] = f.policy_checksum
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(body)
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    parsed = AssembledReleaseSnapshot.model_validate(body)
    f.release.snapshot = parsed.model_dump(mode="json")
    f.release.checksum = payload_checksum(f.release.snapshot)
    release_ref = f.request.context.release.model_copy(update={"checksum": f.release.checksum})
    f.request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"release": release_ref})}
    )


@pytest.mark.parametrize("effect,conditions", [("deny", {}), ("allow", {"actor_type": ["human"]})])
async def test_valid_frozen_deny_or_condition_restricts_a_current_export_grant(
    effect: str, conditions: dict[str, object]
) -> None:
    f = Fixture()
    resign_selected_policy(f, effect=effect, conditions=conditions)
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and "lineage" not in f.events


async def test_valid_fixed_data_scope_still_restricts_the_task_workspace() -> None:
    f = Fixture()
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"workspace_ids": (uuid4(),)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    resign_selected_policy(f, effect="allow", conditions={})
    with pytest.raises(InvalidMutation, match="outside the current workspace"):
        await f.verify()
    assert "lineage" not in f.events


@pytest.mark.parametrize("change", ["actor", "tenant", "reference"])
async def test_foreign_subject_or_unrequested_input_is_rejected_before_authorization(
    change: str,
) -> None:
    from dataclasses import replace

    f = Fixture()
    if change == "actor":
        f.subject = replace(f.subject, principal_id=uuid4())
    elif change == "tenant":
        f.subject = replace(f.subject, tenant_id=uuid4())
    else:
        f.reference = f.reference.model_copy(update={"artifact_id": uuid4()})
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert not f.events


@pytest.mark.parametrize("denied", [False, True])
async def test_real_export_adapter_composes_before_target_and_sending_day(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    from dataclasses import replace

    from gridcrew_persistence.models import ActivityOperation

    from packages.py.persistence.tests.test_model_call_authority import Fixture as AuthorityFixture

    f, authority = Fixture(), AuthorityFixture()
    scope = f.request.context.scope
    authority.request = f.request
    authority.grant = replace(
        authority.grant,
        context=f.context,
        organization_id=scope.organization_id,
        workspace_id=scope.workspace_id,
        model_policy_reference=f.request.policy,
    )
    authority.operation.request_hash = f.request.request_hash
    authority.operation.tenant_id, authority.operation.task_id = f.tenant, f.task.id

    async def scalar(query: Any) -> Any:
        return (
            authority.operation
            if query.column_descriptions[0]["entity"] is ActivityOperation
            else await f.scalar(query)
        )

    async def download(*_: object) -> object:
        authority.events.append("artifact")
        return f.source

    monkeypatch.setattr(authority, "scalar", scalar)
    monkeypatch.setattr(authority, "download", download)
    authority.authority._export = f.proof
    if denied:
        f.denied = Action.MODEL_INPUT_EXPORT.value
        with pytest.raises(AuthorizationDenied):
            await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert "target" not in authority.events and "calendar" not in authority.events
    else:
        await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert authority.events[-2:] == ["target", "calendar"] and f.events[-1] == "lineage"
