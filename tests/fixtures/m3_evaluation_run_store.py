"""Explicit transaction/storage double for actual evaluation/Task creation code."""

from copy import copy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4, uuid5

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_journals import opening_snapshot_checksum
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.evaluation_journals import EvaluationJournalAnchor, EvaluationJournalOpening
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseInput,
    EvaluationCaseTask,
    EvaluationRound,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetPool
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    OutboxEvent,
    Position,
    Principal,
    Task,
    TemporalDispatchRecord,
    Workspace,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


class FixtureJournalOpenings:
    """Explicit collector/M1 port for SQL writer tests, never source/HTTP evidence."""

    def __init__(self, f: "EvaluationRunSqlFixture") -> None:
        self.f = f
        self.captures = 0
        self.verifications = 0
        self.fail = False
        self.after_capture: Any = None
        self.rows: dict[type[Any], list[Any]] = {}

    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpening:
        self.captures += 1
        assert not self.f.rows.get(Task) and not self.f.rows.get(TemporalDispatchRecord)
        if self.fail:
            raise InvalidMutation("synthetic journal source unavailable")
        identity = uuid5(snapshot.run_id, f"fixture-m1-opening:{self.captures}")
        evidence_id = uuid5(identity, "upload-evidence")
        checksum = opening_snapshot_checksum(snapshot)
        scope = snapshot.scope
        self.rows.setdefault(Artifact, []).append(
            Artifact(
                id=identity,
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                status="active",
            )
        )
        self.rows.setdefault(ArtifactVersion, []).append(
            ArtifactVersion(
                tenant_id=scope.tenant_id,
                artifact_id=identity,
                version=1,
                checksum=checksum,
                size_bytes=2,
                media_type="application/json",
                created_by=subject.principal_id,
                storage_status="available",
                scan_status="clean",
            )
        )
        self.rows.setdefault(Evidence, []).append(
            Evidence(
                id=evidence_id,
                tenant_id=scope.tenant_id,
                organization_id=scope.organization_id,
                workspace_id=scope.workspace_id,
                actor_id=subject.principal_id,
                source_kind="user_upload",
                verification_status="verified",
                checksum=checksum,
            )
        )
        result = EvaluationJournalOpening(
            run_id=snapshot.run_id,
            snapshot_checksum=checksum,
            captured_by=subject.principal_id,
            artifact=PayloadReference(artifact_id=identity, artifact_version=1, checksum=checksum),
            upload_evidence_id=evidence_id,
            size_bytes=2,
            collector_checksum="b" * 64,
            anchors=tuple(
                EvaluationJournalAnchor(
                    environment=env,
                    source_scope=snapshot.scope,
                    covered_environments=(env,),
                    instance_id=uuid4(),
                    document_sequence=0,
                    publication_sequence=0,
                    response_checksum="c" * 64,
                    gateway_checksum="d" * 64,
                    observed_at=datetime.now(UTC),
                )
                for env in environments
            ),
        )
        if self.after_capture is not None:
            self.after_capture()
        return result

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None:
        self.verifications += 1
        if self.fail or snapshot.journal_opening is None:
            raise InvalidMutation("synthetic original journal archive unavailable")

    async def require_start(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None:
        await self.verify(subject, snapshot, environments)


class RunTransaction:
    def __init__(self, f: "EvaluationRunSqlFixture") -> None:
        self.f = f

    async def __aenter__(self) -> None:
        self.before = {k: list(v) for k, v in self.f.rows.items()}

    async def __aexit__(self, error: object, *_: object) -> None:
        if error is None:
            try:
                await self.f.flush()
            except Exception:
                self.f.rows = self.before
                self.f.pending = []
                raise
        else:
            self.f.rows = self.before
            self.f.pending = []


class EvaluationRunSqlFixture(EvaluationRunFixture):
    def __init__(self) -> None:
        super().__init__()
        c, s, d = self.history.receipt, self.suite.snapshot, self.dataset.snapshot
        self.release_row = EmployeeRelease(
            id=c.release_id,
            tenant_id=s.tenant_id,
            digital_employee_id=c.snapshot.employee_id,
            source_kind="assembly",
            status="executable",
            checksum=c.checksum,
            snapshot=c.snapshot.model_dump(mode="json"),
            release_version=c.snapshot.release_version,
            workflow_type=c.snapshot.workflow.type,
            workflow_build_id=c.snapshot.workflow.build_id,
            workflow_contract_version=c.snapshot.workflow.contract_version,
        )
        self.employee_row = DigitalEmployee(
            id=c.snapshot.employee_id,
            tenant_id=s.tenant_id,
            status="active",
            owner_principal_id=c.snapshot.employee.owner_principal_id,
        )
        self.rows: dict[type[Any], list[Any]] = {
            EmployeeRelease: [self.release_row],
            DigitalEmployee: [self.employee_row],
            EvaluationSuite: [
                EvaluationSuite(
                    id=s.suite_id,
                    tenant_id=s.tenant_id,
                    organization_id=s.organization_id,
                    workspace_id=s.workspace_id,
                    status="active",
                )
            ],
            SuiteVersion: [
                SuiteVersion(
                    tenant_id=s.tenant_id,
                    suite_id=s.suite_id,
                    version=s.version,
                    checksum=self.suite.checksum,
                    snapshot=s.model_dump(mode="json"),
                )
            ],
            EvaluationDataset: [
                EvaluationDataset(
                    id=d.dataset_id,
                    tenant_id=d.tenant_id,
                    organization_id=d.organization_id,
                    workspace_id=d.workspace_id,
                    status="active",
                )
            ],
            DatasetVersion: [
                DatasetVersion(
                    tenant_id=d.tenant_id,
                    dataset_id=d.dataset_id,
                    version=d.version,
                    checksum=self.dataset.checksum,
                    snapshot=d.model_dump(mode="json"),
                )
            ],
            EmployeeEvaluationContext: [
                EmployeeEvaluationContext(
                    id=c.evaluation_context_id,
                    tenant_id=s.tenant_id,
                    employee_id=c.snapshot.employee_id,
                    organization_id=s.organization_id,
                    workspace_id=s.workspace_id,
                    principal_id=c.evaluation_principal_id,
                )
            ],
            EmployeeReleaseEvaluationBinding: [
                EmployeeReleaseEvaluationBinding(
                    tenant_id=s.tenant_id,
                    release_id=c.release_id,
                    employee_id=c.snapshot.employee_id,
                    context_id=c.evaluation_context_id,
                )
            ],
            ModelBudgetPool: [
                ModelBudgetPool(
                    profile_key="m3-acceptance-v1",
                    tenant_id=s.tenant_id,
                    created_by=self.subject.principal_id,
                )
            ],
        }
        self.pending: list[Any] = []
        self.flushes = 0
        self.fail_at_flush: int | None = None
        self.journals = FixtureJournalOpenings(self)
        self.writer = SqlEvaluationRunStore(
            cast(async_sessionmaker[AsyncSession], self), self.authority, self.journals
        )
        self.employee_row.position_id = uuid4()
        self.rows[Position] = [
            Position(
                id=self.employee_row.position_id,
                tenant_id=s.tenant_id,
                organization_id=s.organization_id,
                status="active",
            )
        ]
        self.rows[Workspace] = [
            Workspace(
                id=s.workspace_id,
                tenant_id=s.tenant_id,
                organization_id=s.organization_id,
                status="active",
            )
        ]
        self.rows[Principal] = [
            Principal(id=c.evaluation_principal_id, actor_type="service", status="active"),
            Principal(id=self.subject.principal_id, actor_type="human", status="active"),
        ]
        self.rows[Artifact] = [
            Artifact(
                id=identity, tenant_id=s.tenant_id, workspace_id=s.workspace_id, status="active"
            )
            for identity in self.blobs
        ]
        self.rows[ArtifactVersion] = [
            ArtifactVersion(
                tenant_id=s.tenant_id,
                artifact_id=identity,
                version=1,
                checksum=b.checksum,
                size_bytes=b.size_bytes,
                media_type=b.media_type,
                storage_status="available",
                scan_status="clean",
            )
            for identity, b in self.blobs.items()
        ]

    def __call__(self) -> "EvaluationRunSqlFixture":
        return self

    async def __aenter__(self) -> "EvaluationRunSqlFixture":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def begin(self) -> RunTransaction:
        return RunTransaction(self)

    async def execute(self, *_: object) -> None:
        pass

    async def get(self, cls: type[Any], key: Any, *, populate_existing: bool = False) -> Any:
        assert isinstance(populate_existing, bool)
        for row in (*self.rows.get(cls, []), *self.journals.rows.get(cls, [])):
            actual = tuple(getattr(row, c.key) for c in cls.__mapper__.primary_key)
            if actual == (key if isinstance(key, tuple) else (key,)):
                return row
        return None

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls is EvaluationRun:
            params = query.compile().params
            return next(
                (
                    r
                    for r in self.rows.get(cls, [])
                    if r.id == params["id_1"] and r.tenant_id == params["tenant_id_1"]
                ),
                None,
            )
        if cls is ModelBudgetPool:
            return next(iter(self.rows.get(cls, [])), None)
        if cls is EvaluationCaseTask:
            key = query.compile().params["task_id_1"]
            return next((r for r in self.rows.get(cls, []) if r.task_id == key), None)
        assert cls is OutboxEvent
        key = query.compile().params["idempotency_key_1"]
        return next((r for r in self.rows.get(cls, []) if r.idempotency_key == key), None)

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        if cls is EvaluationCaseInput:
            return SimpleNamespace(all=lambda: list(self.rows.get(cls, [])))
        assert cls is EvaluationCaseTask
        params = query.compile().params
        values = sorted(
            (r for r in self.rows.get(cls, []) if r.run_id == params["run_id_1"]),
            key=lambda r: (r.round_number, r.case_id),
        )
        return SimpleNamespace(all=lambda: values)

    def add(self, row: Any) -> None:
        self.pending.append(row)

    def add_all(self, rows: Any) -> None:
        self.pending.extend(rows)

    async def flush(self) -> None:
        self.flushes += 1
        if self.flushes == self.fail_at_flush:
            raise RuntimeError("synthetic transaction storage failure")
        for row in self.pending:
            if isinstance(row, EvaluationRound):
                assert any(r.id == row.run_id for r in self.rows.get(EvaluationRun, []))
                assert any(
                    a.id == row.budget_account_id for a in self.rows.get(ModelBudgetAccount, [])
                )
            elif isinstance(row, EvaluationCaseTask):
                assert any(t.id == row.task_id for t in self.rows.get(Task, []))
            self.rows.setdefault(type(row), []).append(copy(row))
        self.pending = []
