"""Real M1 Artifact/IAM execution with explicit memory SQL and blob ports.

These tests do not connect to a database, auth provider, object server or model.
"""

import copy
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.authorization import ScopeType
from gridcrew_application.evaluation_journals import opening_snapshot_checksum
from gridcrew_application.evaluation_privacy_openings import (
    EvaluationPrivacyOpeningService,
    PrivacyOpeningDocument,
)
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.policy import AuthorizationSnapshot, PolicyGrant, policy_checksum
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    PrivacySourceReference,
    privacy_source_checksum,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot, StartEvaluationRun
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    Evidence,
    Task,
    TemporalDispatchRecord,
)
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_journals import opening_artifacts, replace_archive
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


class OpeningIAM:
    """IAM fact/audit ports only: the actual authorization executor makes decisions."""

    def __init__(self, f: EvaluationRunSqlFixture, snapshot: EvaluationRunSnapshot) -> None:
        self.subject = f.subject
        self.denied: set[str] = set()
        self.enabled = True
        self.loads = 0
        self.denials: list[str] = []
        assert snapshot.scope.organization_id is not None
        assert snapshot.scope.workspace_id is not None
        self.context = ActorContext(
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
            self.subject.tenant_id,
            uuid4(),
            frozenset({snapshot.scope.organization_id}),
            frozenset({snapshot.scope.workspace_id}),
            (),
            self.subject.correlation_id,
            self.subject.trace_id,
        )
        self.grant_id = uuid4()

    async def load(self, **values: Any) -> AuthorizationSnapshot | None:
        self.loads += 1
        if not self.enabled or (
            values["tenant_id"],
            values["principal_id"],
            values["actor_type"],
            values["authentication_method"],
        ) != (
            self.subject.tenant_id,
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
        ):
            return None
        actions = tuple(
            action
            for action in (
                "artifact:create",
                "artifact:create_version",
                "artifact:read",
                "artifact:download",
                "evidence:read",
            )
            if action not in self.denied
        )
        conditions: dict[str, object] = {}
        grant = PolicyGrant(
            self.grant_id,
            1,
            "allow",
            actions,
            conditions,
            1,
            policy_checksum(effect="allow", actions=actions, conditions=conditions),
            ScopeType.TENANT,
        )
        return AuthorizationSnapshot(
            replace(
                self.context,
                correlation_id=values["correlation_id"],
                trace_id=values["trace_id"],
            ),
            (grant,),
        )

    async def record_denial(self, **values: Any) -> None:
        self.denials.append(values["category"])


async def prepare() -> SimpleNamespace:
    f = EvaluationRunSqlFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = f.writer._snapshot(uuid4(), source)
    plan = compile_run_privacy_plan(snapshot)
    iam = OpeningIAM(f, snapshot)
    authorization = AuthorizationService(iam, iam)
    artifacts, store, blobs = opening_artifacts(snapshot.scope, authorization)
    service = EvaluationPrivacyOpeningService(artifacts)
    return SimpleNamespace(
        f=f,
        snapshot=snapshot,
        plan=plan,
        iam=iam,
        authorization=authorization,
        artifacts=artifacts,
        store=store,
        blobs=blobs,
        service=service,
    )


async def capture(x: SimpleNamespace) -> EvaluationPrivacyOpening:
    return cast(EvaluationPrivacyOpening, await x.service.capture(x.f.subject, x.snapshot, x.plan))


def content(x: SimpleNamespace, opening: EvaluationPrivacyOpening) -> bytes:
    version = x.store.versions[opening.artifact.artifact_id, opening.artifact.artifact_version]
    return cast(bytes, x.blobs.data[version.object_key][0])


async def test_server_compiled_180_assignments_are_archived_as_real_m1_upload() -> None:
    x = await prepare()
    opening = await capture(x)
    raw = content(x, opening)
    document = PrivacyOpeningDocument.model_validate_json(raw)
    assert document.plan == x.plan == compile_run_privacy_plan(x.snapshot)
    assert len(document.plan.assignments) == 180
    assert {item.round_number for item in document.plan.assignments} == {1, 2, 3}
    assert len({item.task_id for item in document.plan.assignments}) == 180
    assert document.captured_by == opening.captured_by == x.f.subject.principal_id
    assert document.captured_at == opening.captured_at
    assert opening.scope == x.snapshot.scope and opening.plan_checksum == x.plan.checksum
    assert opening.artifact.checksum == hashlib.sha256(raw).hexdigest()
    assert opening.size_bytes == len(raw)
    assert len(x.store.uploads) == len(x.store.versions) == len(x.store.evidence) == 1
    evidence = x.store.evidence[opening.upload_evidence_id]
    assert evidence.actor_id == opening.captured_by and evidence.verification_status == "verified"
    assert evidence.organization_id == x.plan.scope.organization_id
    assert evidence.workspace_id == x.plan.scope.workspace_id
    assert x.iam.loads > 1 and not x.iam.denials
    assert opening.process_roster is None and opening.route_inventory is None
    assert not {"process_roster", "route_inventory"}.intersection(
        json.loads(opening.model_dump_json())
    )
    assert x.snapshot.privacy_opening is None


async def test_replaying_original_opening_only_reads_and_does_not_create_or_upload() -> None:
    x = await prepare()
    opening = await capture(x)
    snapshot = x.snapshot.model_copy(update={"privacy_opening": opening})
    before = copy.deepcopy((x.store.artifacts, x.store.versions, x.store.uploads, x.blobs.data))
    before_reads = len(x.blobs.reads)
    await x.service.verify(x.f.subject, snapshot, x.plan, opening)
    await x.service.verify(x.f.subject, snapshot, x.plan, opening)
    assert before == (x.store.artifacts, x.store.versions, x.store.uploads, x.blobs.data)
    assert len(x.blobs.reads) == before_reads + 2
    assert all(maximum == 262144 for _key, maximum in x.blobs.reads)
    with pytest.raises(InvalidMutation, match="new exact scoped run"):
        await x.service.capture(x.f.subject, snapshot, x.plan)
    assert before == (x.store.artifacts, x.store.versions, x.store.uploads, x.blobs.data)


def upgrade_compiler(monkeypatch: pytest.MonkeyPatch) -> None:
    from gridcrew_application import evaluation_privacy_sources as compiler

    monkeypatch.setattr(compiler, "privacy_sources_compiler_checksum", lambda: "f" * 64)


async def test_archived_opening_survives_compiler_upgrade_without_replacing_original_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await prepare()
    opening = await capture(x)
    original_bytes = content(x, opening)
    original_document = PrivacyOpeningDocument.model_validate_json(original_bytes)
    before = copy.deepcopy((x.store.artifacts, x.store.versions, x.store.uploads, x.blobs.data))
    snapshot = x.snapshot.model_copy(update={"privacy_opening": opening})
    upgrade_compiler(monkeypatch)
    current = compile_run_privacy_plan(snapshot)
    assert current.compiler_checksum != original_document.plan.compiler_checksum
    assert current.checksum != opening.plan_checksum
    assert current.model_dump(exclude={"checksum", "compiler_checksum"}) == x.plan.model_dump(
        exclude={"checksum", "compiler_checksum"}
    )
    with pytest.raises(InvalidMutation, match="server-derived"):
        await x.service.verify(x.f.subject, snapshot, x.plan, opening)
    with pytest.raises(InvalidMutation, match="original plan"):
        await x.service.verify(x.f.subject, snapshot, current, opening)
    before_reads = len(x.blobs.reads)
    await x.service.verify_archived(x.f.subject, snapshot, opening)
    await x.service.verify_archived(x.f.subject, snapshot, opening)
    assert len(x.blobs.reads) == before_reads + 2
    assert before == (x.store.artifacts, x.store.versions, x.store.uploads, x.blobs.data)
    assert content(x, opening) == original_bytes
    document = PrivacyOpeningDocument.model_validate_json(content(x, opening))
    assert document == original_document and document.plan.checksum == opening.plan_checksum
    assert document.plan.compiler_checksum == x.plan.compiler_checksum
    assert document.plan.compiler_checksum != current.compiler_checksum
    assert opening.process_roster is None and opening.route_inventory is None


@pytest.mark.parametrize(
    "change",
    [
        "candidate",
        "rules",
        "assignment_task",
        "assignment_input",
        "compiler_pin",
        "document_actor",
        "snapshot_owner",
        "opening_owner",
    ],
)
async def test_archived_compiler_compatibility_cannot_relax_original_semantics_or_owner(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    x = await prepare()
    opening = await capture(x)
    snapshot = x.snapshot.model_copy(update={"privacy_opening": opening})
    upgrade_compiler(monkeypatch)
    if change == "snapshot_owner":
        snapshot = snapshot.model_copy(update={"run_id": uuid4()})
    elif change == "opening_owner":
        opening = opening.model_copy(update={"captured_by": uuid4()})
    else:
        # Coherent storage hashes are insufficient to authorize changing the
        # archived business semantics. The actual M1 reader still runs here.
        document = json.loads(content(x, opening))
        if change == "document_actor":
            document["captured_by"] = str(uuid4())
        else:
            plan = document["plan"]
            if change.startswith("assignment_"):
                plan["assignments"][0][
                    "task_id" if change == "assignment_task" else "input_digest"
                ] = str(uuid4()) if change == "assignment_task" else "e" * 64
            else:
                field = {
                    "candidate": "candidate_checksum",
                    "rules": "rules_checksum",
                    "compiler_pin": "compiler_checksum",
                }[change]
                plan[field] = "e" * 64
            plan["checksum"] = privacy_source_checksum(
                {key: value for key, value in plan.items() if key != "checksum"}
            )
            if change != "compiler_pin":
                opening = opening.model_copy(update={"plan_checksum": plan["checksum"]})
        changed = assembly_bytes(document)
        digest = replace_archive(
            x.store,
            x.blobs,
            opening.artifact.artifact_id,
            opening.artifact.artifact_version,
            changed,
        )
        evidence = x.store.evidence[opening.upload_evidence_id]
        x.store.evidence[evidence.id] = replace(evidence, checksum=digest)
        opening = opening.model_copy(
            update={
                "artifact": opening.artifact.model_copy(update={"checksum": digest}),
                "size_bytes": len(changed),
            }
        )
    with pytest.raises((InvalidMutation, ValidationError)):
        await x.service.verify_archived(x.f.subject, snapshot, opening)
    assert len(x.store.uploads) == len(x.store.versions) == 1


@pytest.mark.parametrize("action", ["artifact:read", "artifact:download", "evidence:read"])
async def test_archived_opening_after_compiler_upgrade_still_requires_current_m1_permission(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    x = await prepare()
    opening = await capture(x)
    upgrade_compiler(monkeypatch)
    x.iam.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.service.verify_archived(x.f.subject, x.snapshot, opening)
    assert x.iam.denials and len(x.store.uploads) == 1


@pytest.mark.parametrize(
    "action",
    [
        "artifact:create",
        "artifact:create_version",
        "artifact:read",
        "artifact:download",
        "evidence:read",
    ],
)
async def test_actual_m1_authorization_failure_cannot_finish_an_opening(action: str) -> None:
    x = await prepare()
    x.iam.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await capture(x)
    assert x.iam.denials
    assert not any(x.f.rows.get(kind) for kind in (EvaluationRun, Task, TemporalDispatchRecord))


@pytest.mark.parametrize("action", ["artifact:read", "artifact:download", "evidence:read"])
async def test_original_opening_cannot_borrow_prior_read_permission_after_revocation(
    action: str,
) -> None:
    x = await prepare()
    opening = await capture(x)
    before = len(x.store.uploads), len(x.store.versions)
    x.iam.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await x.service.verify(x.f.subject, x.snapshot, x.plan, opening)
    assert before == (len(x.store.uploads), len(x.store.versions))


@pytest.mark.parametrize("change", ["revoke", "artifact_scope", "evidence_actor"])
async def test_post_io_permission_or_source_change_rejects_readback(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    x = await prepare()
    opening = await capture(x)
    original = x.blobs.get_bytes_bounded

    def after_read(key: str, maximum: int) -> bytes:
        raw = original(key, maximum)
        if change == "revoke":
            x.iam.enabled = False
        elif change == "artifact_scope":
            artifact = x.store.artifacts[opening.artifact.artifact_id]
            x.store.artifacts[artifact.id] = replace(artifact, workspace_id=uuid4())
        else:
            evidence = x.store.evidence[opening.upload_evidence_id]
            x.store.evidence[evidence.id] = replace(evidence, actor_id=uuid4())
        return cast(bytes, raw)

    monkeypatch.setattr(x.blobs, "get_bytes_bounded", after_read)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ArtifactStorageUnavailable)):
        await x.service.verify(x.f.subject, x.snapshot, x.plan, opening)
    assert len(x.store.uploads) == 1


@pytest.mark.parametrize(
    "change",
    [
        "bytes",
        "artifact_scope",
        "artifact_status",
        "evidence_actor",
        "evidence_kind",
        "evidence_status",
        "evidence_checksum",
        "run",
        "opening_actor",
        "size",
        "plan_hash",
    ],
)
async def test_changed_original_range_actor_bytes_or_plan_binding_is_rejected(change: str) -> None:
    x = await prepare()
    opening = await capture(x)
    if change == "bytes":
        version = x.store.versions[opening.artifact.artifact_id, opening.artifact.artifact_version]
        x.blobs.data[version.object_key] = b"{}", version.media_type
    elif change.startswith("artifact_"):
        artifact = x.store.artifacts[opening.artifact.artifact_id]
        x.store.artifacts[artifact.id] = replace(
            artifact,
            **{
                "workspace_id" if change == "artifact_scope" else "status": (
                    uuid4() if change == "artifact_scope" else "disabled"
                )
            },
        )
    elif change.startswith("evidence_"):
        evidence = x.store.evidence[opening.upload_evidence_id]
        name, value = {
            "evidence_actor": ("actor_id", uuid4()),
            "evidence_kind": ("source_kind", "not_original_upload"),
            "evidence_status": ("verification_status", "failed"),
            "evidence_checksum": ("checksum", "f" * 64),
        }[change]
        x.store.evidence[evidence.id] = replace(evidence, **{name: value})
    else:
        name, value = {
            "run": ("run_id", uuid4()),
            "opening_actor": ("captured_by", uuid4()),
            "size": ("size_bytes", opening.size_bytes + 1),
            "plan_hash": ("plan_checksum", "f" * 64),
        }[change]
        opening = opening.model_copy(update={name: value})
    with pytest.raises((AuthorizationDenied, InvalidMutation, ArtifactStorageUnavailable)):
        await x.service.verify(x.f.subject, x.snapshot, x.plan, opening)


async def test_coherently_relabelled_storage_bytes_cannot_change_original_document_actor() -> None:
    x = await prepare()
    opening = await capture(x)
    document = json.loads(content(x, opening))
    document["captured_by"] = str(uuid4())
    changed = assembly_bytes(document)
    checksum = replace_archive(
        x.store,
        x.blobs,
        opening.artifact.artifact_id,
        opening.artifact.artifact_version,
        changed,
    )
    evidence = x.store.evidence[opening.upload_evidence_id]
    x.store.evidence[evidence.id] = replace(evidence, checksum=checksum)
    opening = opening.model_copy(
        update={
            "artifact": opening.artifact.model_copy(update={"checksum": checksum}),
            "size_bytes": len(changed),
        }
    )
    with pytest.raises(InvalidMutation, match="original plan"):
        await x.service.verify(x.f.subject, x.snapshot, x.plan, opening)


@pytest.mark.parametrize("field", ["process_roster", "route_inventory"])
async def test_caller_cannot_bolt_unobserved_runtime_sources_onto_plan_opening(field: str) -> None:
    x = await prepare()
    opening = await capture(x)
    source = PrivacySourceReference.model_validate(
        {
            "kind": field,
            "scope": opening.scope.model_dump(mode="json"),
            "artifact": opening.artifact.model_dump(mode="json"),
            "evidence_id": str(opening.upload_evidence_id),
            "source_checksum": opening.plan_checksum,
            "captured_by": str(opening.captured_by),
            "captured_at": opening.captured_at.isoformat(),
            "size_bytes": opening.size_bytes,
        }
    )
    forged = opening.model_copy(update={field: source})
    with pytest.raises(InvalidMutation, match="actual producer"):
        await x.service.verify(x.f.subject, x.snapshot, x.plan, forged)


@pytest.mark.parametrize("change", ["candidate", "rules", "assignment", "subject_tenant"])
async def test_server_derived_plan_is_fixed_before_m1_side_effects(change: str) -> None:
    x = await prepare()
    plan = x.plan
    subject = x.f.subject
    if change == "subject_tenant":
        subject = replace(subject, tenant_id=uuid4())
    else:
        body = plan.model_dump(mode="json")
        if change == "assignment":
            body["assignments"][0]["task_id"] = str(uuid4())
        else:
            body["candidate_checksum" if change == "candidate" else "rules_checksum"] = "f" * 64
        body["checksum"] = privacy_source_checksum(
            {key: value for key, value in body.items() if key != "checksum"}
        )
        plan = EvaluationPrivacyPlan.model_validate(body)
    with pytest.raises(InvalidMutation):
        await x.service.capture(subject, x.snapshot, plan)
    assert not x.store.artifacts and not x.store.uploads and not x.blobs.data


async def test_legacy_none_omission_and_original_journal_hash_remain_compatible() -> None:
    x = await prepare()
    original = x.snapshot.model_dump(mode="json")
    assert "privacy_opening" not in original
    old_algorithm = hashlib.sha256(
        assembly_bytes({key: value for key, value in original.items() if key != "journal_opening"})
    ).hexdigest()
    assert opening_snapshot_checksum(x.snapshot) == old_algorithm
    opening = await capture(x)
    bound = x.snapshot.model_copy(update={"privacy_opening": opening})
    assert opening_snapshot_checksum(bound) == old_algorithm
    assert compile_run_privacy_plan(bound) == x.plan
    assert EvaluationRunSnapshot.model_validate(original) == x.snapshot


def test_client_cannot_supply_private_opening_plan_or_runtime_sources() -> None:
    f = EvaluationRunSqlFixture()
    for name in ("privacy_opening", "privacy_plan", "process_roster", "route_inventory"):
        with pytest.raises(ValueError):
            StartEvaluationRun.model_validate({**f.request_run.model_dump(mode="json"), name: {}})


class SqlOpeningPort:
    """Explicit archive port for actual SQL writer ordering/identity tests only.

    It supplies metadata rows, not M1 or object-storage completion evidence.
    The separate service tests above execute the actual ArtifactService.
    """

    def __init__(self, f: EvaluationRunSqlFixture) -> None:
        self.f = f
        self.captures = 0
        self.verifications = 0
        self.corrupt_version = False
        self.original: EvaluationPrivacyOpening | None = None

    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
    ) -> EvaluationPrivacyOpening:
        self.captures += 1
        assert not self.f.rows.get(Task) and not self.f.rows.get(TemporalDispatchRecord)
        assert plan == compile_run_privacy_plan(snapshot)
        identity, evidence_id = uuid4(), uuid4()
        raw = assembly_bytes(plan.model_dump(mode="json"))
        digest = hashlib.sha256(raw).hexdigest()
        opening = EvaluationPrivacyOpening(
            run_id=snapshot.run_id,
            scope=snapshot.scope,
            plan_checksum=plan.checksum,
            captured_by=subject.principal_id,
            captured_at=datetime.now(UTC),
            artifact=PayloadReference(artifact_id=identity, artifact_version=1, checksum=digest),
            upload_evidence_id=evidence_id,
            size_bytes=len(raw),
        )
        self.f.journals.rows.setdefault(Artifact, []).append(
            Artifact(
                id=identity,
                tenant_id=snapshot.scope.tenant_id,
                workspace_id=snapshot.scope.workspace_id,
                status="active",
            )
        )
        self.f.journals.rows.setdefault(ArtifactVersion, []).append(
            ArtifactVersion(
                tenant_id=snapshot.scope.tenant_id,
                artifact_id=identity,
                version=1,
                checksum="f" * 64 if self.corrupt_version else digest,
                size_bytes=len(raw),
                media_type="application/json",
                created_by=subject.principal_id,
                storage_status="available",
                scan_status="clean",
            )
        )
        self.f.journals.rows.setdefault(Evidence, []).append(
            Evidence(
                id=evidence_id,
                tenant_id=snapshot.scope.tenant_id,
                organization_id=snapshot.scope.organization_id,
                workspace_id=snapshot.scope.workspace_id,
                actor_id=subject.principal_id,
                source_kind="user_upload",
                verification_status="verified",
                checksum=digest,
            )
        )
        self.original = opening
        return opening

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
        opening: EvaluationPrivacyOpening,
    ) -> None:
        self.verifications += 1
        assert opening == self.original and snapshot.privacy_opening == opening
        assert plan == compile_run_privacy_plan(snapshot)
        assert opening.captured_by == subject.principal_id

    async def verify_archived(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        opening: EvaluationPrivacyOpening,
    ) -> None:
        # This SQL ordering port supplies no original M1 bytes. Only the actual
        # ArtifactService tests above exercise cross-version archive semantics.
        await self.verify(subject, snapshot, compile_run_privacy_plan(snapshot), opening)


async def test_actual_run_store_binds_original_opening_before_180_tasks_and_replays_read_only() -> (
    None
):
    f = EvaluationRunSqlFixture()
    port = SqlOpeningPort(f)
    f.writer._privacy_openings = port
    first = await f.writer.create(f.subject, f.request_run, "privacy-opening-store")
    snapshot = EvaluationRunSnapshot.model_validate(f.rows[EvaluationRun][0].snapshot)
    assert snapshot.privacy_opening == port.original and port.captures == 1
    assert len(f.rows[Task]) == len(compile_run_privacy_plan(snapshot).assignments) == 180
    before = (
        len(f.rows[Task]),
        len(f.rows[TemporalDispatchRecord]),
        sum(len(rows) for rows in f.journals.rows.values()),
    )
    assert await f.writer.create(f.subject, f.request_run, "privacy-opening-store") == first
    assert port.captures == 1 and port.verifications >= 3
    assert before == (
        len(f.rows[Task]),
        len(f.rows[TemporalDispatchRecord]),
        sum(len(rows) for rows in f.journals.rows.values()),
    )
    f.writer._privacy_openings = None
    with pytest.raises(InvalidMutation, match="reader is not configured"):
        await f.writer.create(f.subject, f.request_run, "privacy-opening-store")
    assert port.captures == 1 and len(f.rows[Task]) == 180


async def test_actual_run_store_final_sql_pin_refuses_changed_privacy_archive_before_dispatch() -> (
    None
):
    f = EvaluationRunSqlFixture()
    port = SqlOpeningPort(f)
    port.corrupt_version = True
    f.writer._privacy_openings = port
    with pytest.raises(InvalidMutation, match="archive or original upload Evidence changed"):
        await f.writer.create(f.subject, f.request_run, "privacy-opening-store-corrupt")
    assert port.captures == 1 and port.verifications == 1
    assert not any(f.rows.get(kind) for kind in (EvaluationRun, Task, TemporalDispatchRecord))
    assert port.original is not None  # Retained external archive, not a fabricated Run.
