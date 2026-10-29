"""Real sandbox service/SQL and v2 resolver over declared in-memory transaction/byte ports.

These ports are software vectors; they do not prove PostgreSQL, providers or native execution.
"""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.acceptance_decisions import acceptance_decision_validator
from gridcrew_application.artifacts import (
    ArtifactDownload,
    ValidatedArtifactUpload,
    validate_artifact_upload,
)
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.sandbox_tasks import SandboxTaskService
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.gateways import GatewayExecutionContext, ModelCallInputs
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.sandbox_tasks import (
    CreateSandboxTaskRequest,
    SandboxDatasetPin,
    SandboxTaskResult,
    sandbox_round_identity,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.assembly_models import EmployeeEvaluationContext
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_request_inputs import (
    approved_evaluation_request,
    classify_task_model_input,
    required_evaluation_observations,
)
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseInput,
    EvaluationCaseTask,
    EvaluationRun,
)
from gridcrew_persistence.formal_task_start import SqlAssembledTaskStartQualification
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetTaskBinding
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    AuditEvent,
    OutboxEvent,
    Task,
    TaskInputArtifact,
    TemporalDispatchRecord,
    Workspace,
)
from gridcrew_persistence.sandbox_task_models import SandboxTaskBinding
from gridcrew_persistence.sandbox_task_sources import (
    approved_sandbox_request,
    sandbox_task_start_source,
)
from gridcrew_persistence.sandbox_task_start import SqlSandboxTaskStartQualification
from gridcrew_persistence.sandbox_tasks import SqlSandboxTasks
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


class Fixture(EvaluationRunSqlFixture):
    def __init__(
        self, monkeypatch: Any, *, dataset_schema: int = 2, case_id: str = "file_verify-N04"
    ) -> None:
        super().__init__()
        self.clock = datetime.now(UTC)
        self.denied_artifacts: set[UUID] = set()
        self.copy_workspaces: dict[UUID, UUID] = {}
        self.after_upload: Any = None
        self.validated_uploads: list[ValidatedArtifactUpload] = []
        old = self.dataset.snapshot
        snapshot = old
        if dataset_schema == 2:
            snapshot = EvaluationDatasetSnapshot.model_validate(
                {
                    **old.model_dump(mode="json"),
                    "schema_version": 2,
                    "request_manifest": synthetic_request_manifest().model_dump(mode="json"),
                }
            )
        checksum = payload_checksum(snapshot.model_dump(mode="json"))
        self.dataset = self.dataset.model_copy(update={"snapshot": snapshot, "checksum": checksum})
        self.rows[DatasetVersion][0].snapshot = snapshot.model_dump(mode="json")
        self.rows[DatasetVersion][0].checksum = checksum
        self.rows[EvaluationDataset][0].owner_principal_id = self.subject.principal_id
        self.case = next(c for c in evaluation_preset().cases if c.case_id == case_id)
        approved = case_input_for_dataset(snapshot, checksum, self.case)
        self.original_goal = PayloadReference(
            artifact_id=uuid4(), artifact_version=1, checksum=approved.checksum
        )
        self.blobs[self.original_goal.artifact_id] = ArtifactDownload(
            "goal", approved.media_type, approved.checksum, len(approved.content), approved.content
        )
        self.rows[Artifact].append(
            Artifact(
                id=self.original_goal.artifact_id,
                tenant_id=old.tenant_id,
                workspace_id=old.workspace_id,
                status="active",
            )
        )
        self.rows[ArtifactVersion].append(
            ArtifactVersion(
                tenant_id=old.tenant_id,
                artifact_id=self.original_goal.artifact_id,
                version=1,
                checksum=approved.checksum,
                size_bytes=len(approved.content),
                media_type=approved.media_type,
                storage_status="available",
                scan_status="clean",
            )
        )
        self.rows[EvaluationCaseInput] = [
            EvaluationCaseInput(
                tenant_id=old.tenant_id,
                dataset_id=old.dataset_id,
                dataset_version=old.version,
                case_id=self.case.case_id,
                artifact_id=self.original_goal.artifact_id,
                artifact_version=1,
                checksum=approved.checksum,
                preset_checksum=old.preset_checksum,
            )
        ]
        target = uuid4()
        c = self.history.receipt.model_copy(update={"evaluation_workspace_id": target})
        self.history = self.history.model_copy(update={"receipt": c})
        q = self.inspection.qualified
        assert q is not None
        self.inspection = replace(
            self.inspection,
            qualified=replace(q, facts=replace(q.facts, evaluation_workspace_id=target)),
        )
        self.rows[EmployeeEvaluationContext][0].workspace_id = target
        self.rows[Workspace].append(
            Workspace(
                id=target,
                tenant_id=old.tenant_id,
                organization_id=old.organization_id,
                status="active",
            )
        )
        self.store = SqlSandboxTasks(cast(Any, self), cast(Any, self))
        policy_ref = c.snapshot.content.model_policy
        assert policy_ref is not None

        async def policy(*_: object) -> Any:
            return SimpleNamespace(
                checksum=policy_ref.checksum,
                snapshot=SimpleNamespace(
                    scope=policy_ref.scope,
                    definition=ModelPolicyDefinition(name="Software sandbox policy"),
                ),
            )

        async def parent(*_: object) -> Any:
            return SimpleNamespace(status="active")

        async def lock(*_: object) -> None:
            pass

        monkeypatch.setattr("gridcrew_persistence.sandbox_tasks.lock_publication_iam", lock)
        self.sandbox_service = SandboxTaskService(
            cast(Any, self),
            cast(Any, SimpleNamespace(get_candidate_history=self.candidate)),
            cast(Any, SimpleNamespace(verify_for_run=self.verify_dataset)),
            cast(Any, SimpleNamespace(resolve_employee_release=self.resolve_release)),
            cast(Any, SimpleNamespace(get_object=parent, get_version=policy)),
            cast(Any, self),
            cast(Any, SimpleNamespace()),
            self.store,
        )
        self.sandbox_request = CreateSandboxTaskRequest(
            candidate_checksum=c.checksum,
            dataset=SandboxDatasetPin(
                dataset_id=old.dataset_id, version=old.version, checksum=checksum
            ),
            case_id=self.case.case_id,
            budget_round_key="debug",
            reason="单例合成沙箱测试",
        )

    async def get_artifact(self, subject: Any, identity: UUID) -> Any:
        if identity in self.denied_artifacts:
            raise AuthorizationDenied("Explicit software original read denial")
        row = await self.get(Artifact, identity)
        if row is None:
            raise InvalidMutation("Explicit missing Artifact")
        return SimpleNamespace(
            tenant_id=row.tenant_id,
            organization_id=self.workspace.organization_id,
            workspace_id=row.workspace_id,
            status=row.status,
        )

    async def download_bounded(
        self, subject: Any, identity: UUID, version: int, *, max_bytes: int
    ) -> ArtifactDownload:
        await self.get_artifact(subject, identity)
        data = await self.download(subject, identity, version)
        assert data.size_bytes <= max_bytes
        return data

    async def create_artifact(self, subject: Any, **kwargs: Any) -> Any:
        value = await super().create_artifact(subject, **kwargs)
        if await self.get(Artifact, value.id) is None:
            self.rows[Artifact].append(
                Artifact(
                    id=value.id,
                    tenant_id=subject.tenant_id,
                    workspace_id=kwargs["workspace_id"],
                    status="active",
                )
            )
        self.copy_workspaces[value.id] = kwargs["workspace_id"]
        return value

    async def upload_version(self, subject: Any, identity: UUID, **kwargs: Any) -> Any:
        validated = await validate_artifact_upload(
            filename=kwargs["filename"],
            media_type=kwargs["media_type"],
            chunks=kwargs["chunks"],
            expected_checksum=kwargs["expected_checksum"],
            max_bytes=65536,
        )
        self.validated_uploads.append(validated)

        async def chunks() -> AsyncIterator[bytes]:
            yield validated.content

        kwargs["chunks"] = chunks()
        result = await super().upload_version(subject, identity, **kwargs)
        if await self.get(ArtifactVersion, (subject.tenant_id, identity, 1)) is None:
            data = self.blobs[identity]
            self.rows[ArtifactVersion].append(
                ArtifactVersion(
                    tenant_id=subject.tenant_id,
                    artifact_id=identity,
                    version=1,
                    checksum=data.checksum,
                    size_bytes=data.size_bytes,
                    media_type=data.media_type,
                    storage_status="available",
                    scan_status="clean",
                )
            )
        if self.after_upload:
            self.after_upload()
        return result

    async def scalar(self, query: Any) -> Any:
        if str(query) == "SELECT clock_timestamp()":
            return self.clock
        cls = query.column_descriptions[0]["entity"]
        if cls in {TemporalDispatchRecord, Task, TaskInputArtifact}:
            values = (await self.scalars(query)).all()
            return values[0] if values else None
        if cls not in {ModelBudgetAccount, OutboxEvent, EvaluationCaseTask} and not self.rows.get(
            cls
        ):
            return None
        return await super().scalar(query)

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls in {TaskInputArtifact, TemporalDispatchRecord, Task}:
            params = query.compile().params
            values = list(self.rows.get(cls, []))
            for key, value in params.items():
                attr = key.rsplit("_", 1)[0]
                if attr in {"tenant_id", "task_id", "target_id", "id", "input_role"}:
                    values = [r for r in values if getattr(r, attr) == value]
            return SimpleNamespace(all=lambda: values)
        return await super().scalars(query)

    async def execute(self, *_: object) -> Any:
        return SimpleNamespace(all=lambda: [])

    async def flush(self) -> None:
        for row in self.pending:
            if isinstance(row, Task):
                row.version = 1
        await super().flush()

    async def create(self, key: str = "one-sandbox") -> Any:
        return await self.sandbox_service.create(
            self.subject, self.history.receipt.release_id, self.sandbox_request, key
        )


async def test_single_case_clones_only_needed_inputs_and_uses_existing_kernel(
    monkeypatch: Any,
) -> None:
    f = Fixture(monkeypatch)
    task = await f.create()
    assert task.input_manifest["purpose"] == "sandbox"
    assert (
        task.workspace_id
        == f.history.receipt.evaluation_workspace_id
        != f.dataset.snapshot.workspace_id
    )
    assert (
        len(f.rows[Task])
        == len(f.rows[SandboxTaskBinding])
        == len(f.rows[TemporalDispatchRecord])
        == 1
    )
    assert len(f.rows[ModelBudgetTaskBinding]) == 1
    assert not f.rows.get(EvaluationCaseTask) and not f.rows.get(EvaluationRun)
    assert len(f.rows[EvaluationCaseInput]) == 1
    assert f.uploads == len(task.inputs) == 1 + len(f.case.input_fixture_references)
    assert len(f.rows[AuditEvent]) == 1 and len(f.rows[OutboxEvent]) == 1
    raw = f.rows[Task][0]
    source = await sandbox_task_start_source(cast(Any, f), raw, f.release_row)
    assert source.workspace_id == task.workspace_id
    approved = await approved_sandbox_request(cast(Any, f), raw)
    goal = PayloadReference.model_validate(task.input_manifest["goal_input"])
    assert (
        await approved_evaluation_request(cast(Any, f), task.tenant_id, task.id, goal) == approved
    )
    assert (
        await classify_task_model_input(
            cast(Any, f), task.tenant_id, task.id, goal, f.blobs[goal.artifact_id]
        )
    ).request_binding is not None
    assert tuple(b.artifact for b in approved.source_bindings) == tuple(
        PayloadReference.model_validate(v) for v in task.input_manifest["sources"]
    )
    before = (f.uploads, len(f.rows[TemporalDispatchRecord]))
    assert (await f.create()).id == task.id
    assert before == (f.uploads, len(f.rows[TemporalDispatchRecord]))


@pytest.mark.parametrize(
    ("case_id", "source_media_type"),
    [("file_verify-N04", "application/json"), ("file_verify-N02", "text/plain")],
)
async def test_sandbox_copies_pass_the_official_upload_contract_for_json_and_text_sources(
    monkeypatch: Any,
    case_id: str,
    source_media_type: str,
) -> None:
    f = Fixture(monkeypatch, case_id=case_id)
    record = await f.create()
    assert f.validated_uploads[0].media_type == "application/json"
    sources = f.validated_uploads[1:]
    assert sources and {upload.media_type for upload in sources} == {source_media_type}
    assert {upload.checksum for upload in f.validated_uploads} == {
        reference["checksum"]
        for reference in (record.input_manifest["goal_input"], *record.input_manifest["sources"])
    }
    assert all(
        upload.content and upload.size_bytes == len(upload.content)
        for upload in f.validated_uploads
    )


async def test_same_candidate_round_key_shares_original_30_budget(monkeypatch: Any) -> None:
    f = Fixture(monkeypatch)
    a, b = await f.create("first"), await f.create("second")
    assert a.id != b.id
    assert len(f.rows[ModelBudgetAccount]) == 1
    account = f.rows[ModelBudgetAccount][0]
    assert account.limit_amount <= 30 and account.held_amount == 0
    assert {r.round_account_id for r in f.rows[ModelBudgetTaskBinding]} == {account.id}


@pytest.mark.parametrize("dataset_schema", [1, 2])
async def test_sandbox_keeps_v1_compatibility_and_v2_complete_observations(
    monkeypatch: Any,
    dataset_schema: int,
) -> None:
    f = Fixture(monkeypatch, dataset_schema=dataset_schema)
    task = await f.create()
    c = f.history.receipt
    policy = c.snapshot.content.model_policy
    assert policy is not None
    request = ModelCallInputs(
        context=GatewayExecutionContext(
            scope=AssetScopeContract(
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            ),
            owner_type="task",
            owner_id=task.id,
            release=AssetVersionContract(
                kind="employee_release",
                scope=c.snapshot.scope,
                object_id=c.release_id,
                version=c.snapshot.release_version,
                checksum=c.checksum,
            ),
            purpose="sandbox",
            input_revision=1,
            input_digest=task.input_digest,
            run_generation=1,
            logical_step="initial-plan",
            actor_principal_id=c.evaluation_principal_id,
            correlation_id=uuid4(),
        ),
        policy=policy,
        operation="plan",
        input_references=(
            PayloadReference.model_validate(task.input_manifest["goal_input"]),
            *(PayloadReference.model_validate(v) for v in task.input_manifest["sources"]),
        ),
        output_contract=acceptance_decision_validator().contract,
        deadline=f.clock + timedelta(seconds=300),
        max_input_tokens=8000,
        max_output_tokens=2000,
    )
    # Prompt recognition is covered separately; select the SQL-backed observation branch explicitly.
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.observation_release", lambda _: True
    )
    result = await required_evaluation_observations(cast(Any, f), cast(Any, request), c.snapshot)
    assert result is not None and bool(result.items) == (dataset_schema == 2)
    assert {item.artifact for item in result.items} <= set(request.input_references[1:])
    approved = await approved_evaluation_request(
        cast(Any, f), task.tenant_id, task.id, request.input_references[0]
    )
    assert (approved is not None) == (dataset_schema == 2)
    if approved is not None:
        assert approved.request_binding is not None and approved.request_manifest is not None
    f.rows[SandboxTaskBinding] = []
    with pytest.raises(InvalidMutation, match="immutable original input binding"):
        await required_evaluation_observations(cast(Any, f), cast(Any, request), c.snapshot)


@pytest.mark.parametrize("action", ["task:create", "evaluation:run"])
async def test_denied_destination_permission_creates_no_copies_or_task(
    monkeypatch: Any, action: str
) -> None:
    f = Fixture(monkeypatch)
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.create()
    assert f.uploads == 0 and not f.rows.get(Task)


async def test_original_read_revocation_after_clone_prevents_commit(monkeypatch: Any) -> None:
    f = Fixture(monkeypatch)
    f.after_upload = lambda: f.denied_artifacts.add(f.original_goal.artifact_id)
    with pytest.raises(AuthorizationDenied):
        await f.create()
    assert f.uploads > 0 and not f.rows.get(Task) and not f.rows.get(ModelBudgetAccount)


async def test_conflicting_key_cannot_create_a_second_task(monkeypatch: Any) -> None:
    f = Fixture(monkeypatch)
    await f.create()
    f.sandbox_request = f.sandbox_request.model_copy(update={"reason": "different"})
    with pytest.raises(IdempotencyConflict):
        await f.create()
    assert len(f.rows[Task]) == 1


@pytest.mark.parametrize("fault", ["copy", "context", "dataset", "goal", "evaluation"])
async def test_v2_binding_reader_rejects_tampered_source_graph(
    monkeypatch: Any, fault: str
) -> None:
    f = Fixture(monkeypatch)
    task = await f.create()
    raw = f.rows[Task][0]
    if fault == "copy":
        goal = PayloadReference.model_validate(task.input_manifest["goal_input"])
        (await f.get(Artifact, goal.artifact_id)).workspace_id = f.dataset.snapshot.workspace_id
    elif fault == "context":
        f.rows[EmployeeEvaluationContext][0].principal_id = uuid4()
    elif fault == "dataset":
        f.rows[DatasetVersion][0].checksum = "f" * 64
    elif fault == "goal":
        raw.goal = "changed"
    else:
        f.rows[EvaluationCaseTask] = [EvaluationCaseTask(tenant_id=task.tenant_id, task_id=task.id)]
    with pytest.raises(InvalidMutation):
        await approved_sandbox_request(cast(Any, f), raw)


@pytest.mark.parametrize(
    "change",
    [
        {"purpose": "formal"},
        {"workspace_id": str(uuid4())},
        {"execution_principal_id": str(uuid4())},
        {"budget_round_key": "../unsafe"},
        {"reason": " padded "},
    ],
)
def test_client_cannot_select_execution_authority(
    monkeypatch: Any, change: dict[str, object]
) -> None:
    f = Fixture(monkeypatch)
    with pytest.raises(ValidationError):
        CreateSandboxTaskRequest.model_validate(
            {**f.sandbox_request.model_dump(mode="json"), **change}
        )


async def test_sandbox_v2_missing_manifest_cannot_enter_v1_compatibility(monkeypatch: Any) -> None:
    f = Fixture(monkeypatch)
    task = await f.create()
    row = f.rows[DatasetVersion][0]
    row.snapshot = {**row.snapshot, "request_manifest": None}
    # Preserve the request's original hash pin: relabeling an existing v2 Dataset is denied.
    with pytest.raises(InvalidMutation):
        await approved_evaluation_request(
            cast(Any, f),
            task.tenant_id,
            task.id,
            PayloadReference.model_validate(task.input_manifest["goal_input"]),
        )


def test_sandbox_response_cannot_claim_evaluation_or_formal_purpose() -> None:
    for change in ({"counts_toward_evaluation": True}, {"purpose": "formal"}):
        with pytest.raises(ValidationError) as error:
            SandboxTaskResult.model_validate({"task": {}, **change})
        assert any(item["loc"] == (next(iter(change)),) for item in error.value.errors())


async def test_start_fails_closed_without_sandbox_qualifier_and_rechecks_originals(
    monkeypatch: Any,
) -> None:
    f = Fixture(monkeypatch)
    task = await f.create()
    row = f.rows[TemporalDispatchRecord][0]
    dispatch = SimpleNamespace(
        task_id=task.id,
        tenant_id=task.tenant_id,
        actor_id=f.subject.principal_id,
        actor_type=f.subject.actor_type,
        payload=row.payload,
    )
    qualifier = SqlAssembledTaskStartQualification(cast(Any, f), cast(Any, None), cast(Any, None))
    with pytest.raises(InvalidMutation):
        await qualifier.require_current(cast(Any, dispatch))
    qualifier.sandbox = SqlSandboxTaskStartQualification(cast(Any, f), f.sandbox_service)
    await qualifier.require_current(cast(Any, dispatch))
    f.denied_artifacts.add(f.original_goal.artifact_id)
    with pytest.raises(AuthorizationDenied):
        await qualifier.require_current(cast(Any, dispatch))


async def test_copy_map_exports_keep_original_connector_lineage_and_current_read_permission(
    monkeypatch: Any,
) -> None:
    f = Fixture(monkeypatch)
    await f.create()
    calls = []

    async def workspace(*_: object) -> Any:
        return f.workspace

    async def resolve(subject: Any, space: Any, binding: Any, fixture: Any, **kwargs: Any) -> Any:
        calls.append((subject.principal_id, space.id, binding.source_registration_id))
        return next(
            v
            for v in f.dataset.snapshot.fixtures
            if v.source_registration_id == binding.source_registration_id
        )

    proof = SqlModelInputExportProof(
        cast(Any, f),
        cast(Any, None),
        cast(Any, f),
        cast(Any, SimpleNamespace(get_workspace=workspace)),
        cast(Any, SimpleNamespace(resolve=resolve)),
    )
    await proof._sandbox_originals(cast(Any, f), f.subject, cast(Any, None), f.rows[Task][0])
    assert len(calls) == len(f.case.input_fixture_references)
    assert all(
        actor == f.subject.principal_id and space == f.dataset.snapshot.workspace_id
        for actor, space, _ in calls
    )
    f.denied_artifacts.add(f.original_goal.artifact_id)
    with pytest.raises(AuthorizationDenied):
        await proof._sandbox_originals(cast(Any, f), f.subject, cast(Any, None), f.rows[Task][0])


@pytest.mark.parametrize("stage", [2, 3, 4])
async def test_atomic_store_failure_keeps_clones_but_no_task_budget_or_start_facts(
    monkeypatch: Any, stage: int
) -> None:
    f = Fixture(monkeypatch)
    f.fail_at_flush = stage
    with pytest.raises(RuntimeError, match="synthetic transaction storage failure"):
        await f.create()
    assert f.uploads > 0
    for cls in (
        Task,
        SandboxTaskBinding,
        ModelBudgetTaskBinding,
        ModelBudgetAccount,
        TemporalDispatchRecord,
        AuditEvent,
        OutboxEvent,
    ):
        assert not f.rows.get(cls)


def test_schema_is_one_linear_immutable_fact_table() -> None:
    script = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    revision = script.get_revision("0085_m3_sandbox_task")
    assert revision is not None and revision.down_revision == "0084_m3_compact_prompt_suite"
    assert len(script.get_heads()) == 1
    source = import_module("migrations.versions.0085_m3_sandbox_task").DDL
    assert source.count("CREATE TABLE") == 1
    assert "gridcrew_reject_immutable_row" in source and "DEFERRABLE INITIALLY DEFERRED" in source
    assert "evaluation_case_tasks" in source
    assert "state" not in SandboxTaskBinding.__table__.columns
    assert (
        "prevents destructive downgrade"
        in Path("migrations/versions/0085_m3_sandbox_task.py").read_text()
    )
    tenant, candidate = uuid4(), uuid4()
    assert sandbox_round_identity(tenant, candidate, "same") == sandbox_round_identity(
        tenant, candidate, "same"
    )
    assert sandbox_round_identity(tenant, candidate, "same") != sandbox_round_identity(
        tenant, uuid4(), "same"
    )


def test_0085_adds_sandbox_to_the_existing_before_insert_guard_without_loosening_other_checks() -> (
    None
):
    migration = import_module("migrations.versions.0085_m3_sandbox_task")
    previous = import_module("migrations.versions.0057_m3_qualified_task_purpose")
    original = previous.UPGRADE.split(
        "CREATE FUNCTION gridcrew_evaluation_task_requires_source()", 1
    )[0]
    assert migration.LEGACY_GUARD == original
    assert (
        migration.sandbox_guard().replace(migration.NEW_PURPOSES, migration.OLD_PURPOSES)
        == original
    )
    assert "source_kind<>'acceptance_import'" in migration.sandbox_guard()
    assert (
        "NEW.input_manifest->'schema_version' IS DISTINCT FROM '2'::jsonb"
        in migration.sandbox_guard()
    )
