"""Actual Run/native-query/M1/closing algorithms with explicit SQL/IAM/SDK/blob ports."""

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
    task_workflow_id,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import EvaluationJournalNativeBoundaries
from gridcrew_application.evaluation_journal_closings import (
    EvaluationJournalClosingService,
    EvaluationJournalWindowReader,
    JournalClosingWireWindow,
)
from gridcrew_application.evaluation_journals import (
    EvaluationJournalOpeningService,
    EvaluationJournalReader,
    opening_anchors,
)
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import Action, AuthorizationReader, SecurityAuditWriter
from gridcrew_application.tasks import (
    TaskStore,
    WorkflowExecutionRecord,
    WorkflowExecutionRunRecord,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingPage
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    NativeRunStatus,
)
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_contracts.service_journals import (
    JournalDiagnosticRequest,
    JournalPageInput,
    ServiceJournalPage,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_journal_closings import SqlEvaluationJournalClosings
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_persistence.models import Artifact, ArtifactVersion, Evidence
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_journals import JournalStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_journals import (
    FixtureOpeningReader,
    OpeningM1Store,
    opening_artifacts,
)
from tests.fixtures.m3_evaluation_queries import EvaluationQueryFixture
from tests.fixtures.m3_file_results import MemoryBlobs


class FixtureWindowReader:
    """Real independent SQLite snapshots with a named non-HTTP collection port."""

    def __init__(self, source: JournalStore) -> None:
        self.source, self.reads = source, 0
        self.after_read: Any = None
        self.padding = 0

    def verifier_checksum(self) -> str:
        return "7" * 64

    async def read_source(
        self,
        subject: AuthorizationSubject,
        collection_id: UUID,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        index: int,
    ) -> JournalClosingWireWindow:
        self.reads += 1
        anchor, original = opening_anchors(opening)[index], opening.observations[index]
        request = JournalDiagnosticRequest(
            connector=original.request.connector,
            environment=anchor.environment,
            input=JournalPageInput(
                request_key=f"m3.eval.{collection_id.hex}.closing.{anchor.environment.object_id.hex}",
                after_document_sequence=anchor.document_sequence,
                after_publication_sequence=anchor.publication_sequence,
                expected_instance_id=anchor.instance_id,
            ),
        )
        current = request
        pages: list[EvaluationJournalClosingPage] = []
        while len(pages) < 32:
            raw = assembly_bytes(
                self.source.snapshot(assembly_bytes(current.input.model_dump(mode="json")))
            )
            raw += b" " * self.padding
            parsed = ServiceJournalPage.model_validate_json(raw)
            pages.append(
                EvaluationJournalClosingPage(
                    collection_id=collection_id,
                    run_id=record.snapshot.run_id,
                    run_checksum=record.receipt.checksum,
                    request=current,
                    raw_response=raw.decode(),
                    observed_at=datetime.now(UTC),
                    gateway_checksum="8" * 64,
                )
            )
            if parsed.complete:
                break
            current = request.model_copy(
                update={
                    "input": request.input.model_copy(
                        update={
                            "request_key": request.input.request_key + f".p{len(pages)}",
                            "after_document_sequence": parsed.next_document_sequence,
                            "after_publication_sequence": parsed.next_publication_sequence,
                            "through_document_sequence": parsed.document_end_sequence,
                            "through_publication_sequence": parsed.publication_end_sequence,
                        }
                    )
                }
            )
        checksum = payload_checksum(
            {
                "request": request.model_dump(mode="json"),
                "pages": [hashlib.sha256(p.raw_response.encode()).hexdigest() for p in pages],
                "verifier_checksum": "8" * 64,
            }
        )
        if self.after_read is not None:
            self.after_read()
        return JournalClosingWireWindow(tuple(pages), checksum)


class ClosingFixture(EvaluationQueryFixture):
    def __init__(self) -> None:
        super().__init__()
        self.allowed_principals = {self.subject.principal_id}
        self.stamp = datetime.now(UTC)
        self.native_statuses: dict[UUID, str] = {}
        self.native_changed = False
        self.native_reads = 0
        self.pending_activity = False
        self.actual_authorization = AuthorizationService(
            cast(AuthorizationReader, self), cast(SecurityAuditWriter, self)
        )
        self.task_service._authorization = self.actual_authorization
        self.query_service._authorization = self.actual_authorization
        self.m1: OpeningM1Store
        self.artifacts: ArtifactService
        self.archive_blobs: MemoryBlobs
        self.windows: FixtureWindowReader
        self.documents: DocumentStore
        self.opening_reader: FixtureOpeningReader
        self.closing: EvaluationJournalClosingService
        self.boundaries: EvaluationJournalNativeBoundaries
        self.identity: UUID

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        if (
            args["principal_id"] not in self.allowed_principals
            or args["tenant_id"] != self.subject.tenant_id
        ):
            return None
        actions = tuple(a.value for a in Action if a.value not in self.denied_actions)
        context = ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            uuid5(args["tenant_id"], str(args["principal_id"])),
            organization_scope=frozenset({self.workspace.organization_id}),
            workspace_scope=frozenset({self.workspace.id}),
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        checksum = policy_checksum(effect="allow", actions=actions, conditions={})
        grant = PolicyGrant(
            uuid5(context.tenant_id, checksum),
            1,
            "allow",
            actions,
            {},
            1,
            checksum,
            ScopeType.ORGANIZATION,
            organization_scope=context.organization_scope,
            workspace_scope=context.workspace_scope,
        )
        return AuthorizationSnapshot(context, (grant,))

    async def record_denial(self, **_: Any) -> None:
        pass

    async def get(self, cls: type[Any], key: Any, *, populate_existing: bool = False) -> Any:
        if hasattr(self, "m1"):
            if cls is Artifact and key in self.m1.artifacts:
                a = self.m1.artifacts[key]
                return Artifact(
                    id=a.id, tenant_id=a.tenant_id, workspace_id=a.workspace_id, status=a.status
                )
            if cls is ArtifactVersion and (key[1], key[2]) in self.m1.versions:
                return ArtifactVersion(tenant_id=key[0], **asdict(self.m1.versions[key[1], key[2]]))
            if cls is Evidence and key in self.m1.evidence:
                return Evidence(**asdict(self.m1.evidence[key]))
        return await super().get(cls, key, populate_existing=populate_existing)

    @classmethod
    async def create(
        cls, root: Path, *, rules: FrozenEvaluationRules | None = None
    ) -> "ClosingFixture":
        f = cls()
        if rules is not None:
            suite_snapshot = f.suite.snapshot.model_copy(update={"rules": rules})
            f.suite = f.suite.model_copy(
                update={
                    "snapshot": suite_snapshot,
                    "checksum": payload_checksum(suite_snapshot.model_dump(mode="json")),
                }
            )
            row = f.rows[SuiteVersion][0]
            row.snapshot = suite_snapshot.model_dump(mode="json")
            row.checksum = f.suite.checksum
            f.request_run = f.request_run.model_copy(update={"suite_checksum": f.suite.checksum})
            f.service._current_rules = lambda: rules
        source = await f.authority.prepare(f.subject, f.request_run)
        snapshot = f.writer._snapshot(uuid4(), source)
        f.documents = DocumentStore(root / "source", create=True)
        journals = JournalStore(f.documents, snapshot.scope.model_dump(mode="json"))
        f.opening_reader = FixtureOpeningReader(journals)
        f.artifacts, f.m1, f.archive_blobs = opening_artifacts(
            snapshot.scope, f.actual_authorization
        )
        f.writer._journals = EvaluationJournalOpeningService(f.opening_reader, f.artifacts)
        if rules is not None and rules.privacy_witness_verifier_checksum is not None:
            from tests.fixtures.m3_observer_opening_metadata import ObserverOpeningMetadataPort

            f.writer._privacy_openings = ObserverOpeningMetadataPort(f)
        receipt = await f.writer.create(f.subject, f.request_run, "journal-closing-run")
        f.identity = receipt.run_id
        f.windows = FixtureWindowReader(journals)
        f.attach(f.opening_reader, f.windows)
        return f

    def attach(
        self, admission: EvaluationJournalReader, windows: EvaluationJournalWindowReader
    ) -> None:
        self.task_service._store = cast(
            TaskStore,
            SimpleNamespace(get_task=self.task_record, get_execution=self.execution_record),
        )
        native = EvaluationCaseNativeSourceService(self.query_service, self.task_service, self)
        self.boundaries = EvaluationJournalNativeBoundaries(native)
        self.closing = EvaluationJournalClosingService(
            self.query_service,
            self.boundaries,
            admission,
            windows,
            EvaluationJournalArchives(self.artifacts),
            SqlEvaluationJournalClosings(
                cast(async_sessionmaker[AsyncSession], self), self.actual_authorization
            ),
        )

    async def execution_record(self, tenant: UUID, task_id: UUID) -> WorkflowExecutionRecord:
        assert tenant == self.subject.tenant_id
        run_id = str(uuid5(task_id, "fixture-native-run"))
        return WorkflowExecutionRecord(
            task_id=task_id,
            namespace="fixture-native-boundary",
            workflow_id=task_workflow_id(tenant, task_id),
            workflow_type="DigitalEmployeeTaskWorkflow",
            task_queue="gridcrew.execution.workflow.v1",
            first_run_id=run_id,
            current_run_id=run_id,
            current_generation=1,
            worker_build_id="fixture-native-build",
            workflow_build_id="fixture-native-build",
            runs=(
                WorkflowExecutionRunRecord(
                    1, run_id, None, "fixture-native-build", self.stamp, self.stamp, "failed"
                ),
            ),
        )

    async def read_run(
        self,
        target: EvaluationNativeTarget,
        *,
        authorize_child: Callable[[UUID], Awaitable[None]] | None = None,
        max_history_bytes: int = 8388608,
        max_history_events: int = 8192,
        max_descendant_seconds: float = 30,
    ) -> EvaluationNativeRun:
        self.native_reads += 1
        status = self.native_statuses.get(target.task_id, "failed")
        activities: tuple[EvaluationNativeActivity, ...] = ()
        if self.pending_activity:
            activities = (
                EvaluationNativeActivity(
                    scheduled_event_id=1,
                    activity_id="fixture-pending",
                    activity_type="execute_task_agent_step",
                    task_queue="gridcrew.tool.v1",
                    input_checksum="9" * 64,
                    result_checksum=None,
                    last_started_attempt=1,
                    terminal_started_event_id=None,
                    state="pending",
                    failure_code=None,
                    fact=None,
                ),
            )
        return EvaluationNativeRun(
            target=target,
            status=cast(NativeRunStatus, status),
            started_at=self.stamp,
            closed_at=None if status == "running" else self.stamp,
            observed_at=datetime.now(UTC),
            next_run_id=None,
            first_run_id=target.run_id,
            started_input_checksum="a" * 64,
            continued_input_checksum=None,
            memo_checksum="b" * 64,
            event_count=1,
            history_bytes=1,
            history_checksum=payload_checksum(
                {"task": str(target.task_id), "changed": self.native_changed}
            ),
            worker_build_ids=(),
            cancel_requested=False,
            activities=activities,
            result=None,
            failure_code=None,
        )
