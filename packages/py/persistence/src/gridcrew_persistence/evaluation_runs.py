"""Atomically create a fixed three-round evaluation, real Tasks and reliable start intents.

There is no mutable evaluation state, timer or case scheduler in these tables. The
existing Temporal dispatcher and Task kernel own execution; later scoring must read
actual native outcomes and governed receipts, never infer success from these rows.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceNotFound,
    task_workflow_id,
)
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_cohorts import supplement_source_checksum
from gridcrew_application.evaluation_journals import EvaluationRunJournalOpenings
from gridcrew_application.evaluation_privacy_openings import EvaluationRunPrivacyOpenings
from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_runs import EvaluationRunAuthorizer, EvaluationRunSource
from gridcrew_application.evaluation_runtime_bindings import require_runtime_case_sources
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyOpening
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationCaseTaskReference,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
    EvaluationSourceWindow,
    EvaluationSupplement,
    StartEvaluationRun,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.model_first_business import FILE_RELEASE_SUPPLEMENTS
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_journals import require_opening_pin
from gridcrew_persistence.evaluation_privacy_openings import require_privacy_opening_pin
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseTask,
    EvaluationRound,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.evaluation_workflow import evaluation_start_intent
from gridcrew_persistence.model_budget_accounts import PROFILE, policy_caps
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    DigitalEmployee,
    EmployeeRelease,
    Task,
    TaskInputArtifact,
    TemporalDispatchRecord,
)
from gridcrew_persistence.tasks import _digest

NAMESPACE = EVALUATION_RUN_NAMESPACE
RunAdmission = Callable[[AsyncSession, EvaluationRunSource], Awaitable[None]]
SupplementVerifier = Callable[
    [AuthorizationSubject, EvaluationRunSnapshot, tuple[EvaluationSourceWindow, ...]],
    Awaitable[EvaluationSupplement],
]


class SqlEvaluationRunStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: EvaluationRunAuthorizer,
        journals: EvaluationRunJournalOpenings | None = None,
        *,
        admission: RunAdmission | None = None,
        privacy_openings: EvaluationRunPrivacyOpenings | None = None,
        supplement_verifier: SupplementVerifier | None = None,
    ) -> None:
        self._sessions, self._authority = sessions, authority
        self._journals = journals
        self._admission = admission
        self._privacy_openings = privacy_openings
        self._supplement_verifier = supplement_verifier
        self._privacy_operations = installed_m1_capture()

    @classmethod
    def from_engine(
        cls,
        engine: AsyncEngine,
        authority: EvaluationRunAuthorizer,
        journals: EvaluationRunJournalOpenings | None = None,
        *,
        admission: RunAdmission | None = None,
        privacy_openings: EvaluationRunPrivacyOpenings | None = None,
        supplement_verifier: SupplementVerifier | None = None,
    ) -> "SqlEvaluationRunStore":
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            authority,
            journals,
            admission=admission,
            privacy_openings=privacy_openings,
            supplement_verifier=supplement_verifier,
        )

    async def create(
        self, subject: AuthorizationSubject, request: StartEvaluationRun, key: str
    ) -> EvaluationRunReceipt:
        request = StartEvaluationRun.model_validate(request.model_dump())
        if not key or key != key.strip() or len(key) > 128:
            raise InvalidMutation("Evaluation creation requires a bounded stable Idempotency-Key")
        # Authority is a server-composed service over actual sources, never a body or
        # caller-provided ready/passed flag. No Goal Artifacts are created by this call.
        source = await self._authority.prepare(subject, request)
        context = source.context
        request_hash = payload_checksum(request.model_dump(mode="json"))
        logical_key = payload_checksum({"actor": str(subject.principal_id), "key": key})
        metadata = MutationMetadata(
            Action.EVALUATION_RUN.value,
            f"evaluation-run:{logical_key}",
            request_hash,
            context.policy_versions,
        )
        identity = uuid5(NAMESPACE, f"{subject.tenant_id}:{logical_key}")
        source = replace(source, prospective_run_id=identity)
        snapshot = self._snapshot(identity, source)
        if identity in FILE_RELEASE_SUPPLEMENTS and request.supplement_sources is None:
            raise InvalidMutation("V58 supplement requires its approved archived sources")
        if request.supplement_sources is not None:
            if self._supplement_verifier is None:
                raise InvalidMutation("Governed verification of supplement sources is unavailable")
            supplement = await self._supplement_verifier(
                subject, snapshot, request.supplement_sources
            )
            if supplement.sources != request.supplement_sources:
                raise InvalidMutation(
                    "Supplement preparation changed the requested original sources"
                )
            snapshot = EvaluationRunSnapshot.model_validate(
                {
                    **snapshot.model_dump(),
                    "supplement": supplement,
                    "supplement_sources_checksum": supplement_source_checksum(supplement.sources),
                }
            )
        if self._privacy_operations is not None:
            self._privacy_operations.registration_dataset(identity, source.dataset.snapshot)
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            replay = await replay_result(session, context, metadata, "evaluation_run")
            await self._current_sources(session, source)
            existing = await session.get(EvaluationRun, identity)
            if replay is not None or existing is not None:
                if (
                    existing is None
                    or replay is None
                    or replay.get("run_id") != str(identity)
                    or existing.requested_by != context.principal_id
                    or existing.request_key != key
                    or existing.request_hash != request_hash
                    or EvaluationRunSnapshot.model_validate(existing.snapshot).model_dump(
                        mode="json", exclude={"journal_opening", "privacy_opening"}
                    )
                    != snapshot.model_dump(
                        mode="json", exclude={"journal_opening", "privacy_opening"}
                    )
                    or existing.checksum != payload_checksum(existing.snapshot)
                ):
                    raise IdempotencyConflict(
                        "Evaluation request already has different original assignments"
                    )
                original = EvaluationRunSnapshot.model_validate(existing.snapshot)
                if self._journals is None:
                    raise InvalidMutation("Evaluation journal collection is not configured")
                await self._journals.verify(
                    subject, original, source.suite.snapshot.definition.environments
                )
                await require_opening_pin(session, original, context.principal_id)
                await self._verify_privacy_opening(session, subject, original)
                await self._assignment_fence(subject, source)
                return await self._receipt(session, existing)
            pool = await session.scalar(
                select(ModelBudgetPool)
                .where(ModelBudgetPool.profile_key == PROFILE)
                .with_for_update()
            )
            if pool is None or (pool.profile_key, pool.tenant_id) != (PROFILE, subject.tenant_id):
                raise ResourceNotFound(
                    "Evaluation requires the previously approved tenant funding pool"
                )
            if self._journals is None:
                raise InvalidMutation("Evaluation journal collection is not configured")
            if self._admission is not None:
                await self._admission(session, source)
            opening = await self._journals.capture(
                subject, snapshot, source.suite.snapshot.definition.environments
            )
            snapshot = EvaluationRunSnapshot.model_validate(
                {
                    **snapshot.model_dump(mode="json"),
                    "journal_opening": opening.model_dump(mode="json"),
                }
            )
            if self._privacy_openings is not None:
                privacy = EvaluationPrivacyOpening.model_validate(
                    await self._privacy_openings.capture(
                        subject, snapshot, compile_run_privacy_plan(snapshot)
                    )
                )
                snapshot = EvaluationRunSnapshot.model_validate(
                    {**snapshot.model_dump(), "privacy_opening": privacy}
                )
                await self._verify_privacy_opening(session, subject, snapshot)
            # No Task, funding account or dispatch intent exists until the actual
            # independent boundary and M1 bytes have been fixed and re-authorized.
            await require_opening_pin(session, snapshot, context.principal_id)
            await self._current_sources(session, source)
            await self._assignment_fence(subject, source)
            checksum = payload_checksum(snapshot.model_dump(mode="json"))
            now = datetime.now(UTC)
            row = EvaluationRun(
                id=identity,
                tenant_id=subject.tenant_id,
                organization_id=source.suite.snapshot.organization_id,
                workspace_id=source.suite.snapshot.workspace_id,
                employee_id=source.candidate.snapshot.employee_id,
                release_id=source.candidate.release_id,
                evaluation_context_id=source.candidate.evaluation_context_id,
                suite_id=source.suite.suite.id,
                suite_version=source.suite.snapshot.version,
                dataset_id=source.dataset.dataset.id,
                dataset_version=source.dataset.snapshot.version,
                requested_by=context.principal_id,
                request_key=key,
                request_hash=request_hash,
                snapshot=snapshot.model_dump(mode="json"),
                checksum=checksum,
                created_at=now,
            )
            session.add(row)
            await session.flush()
            specs = {c.case_id: c for c in evaluation_preset().cases}
            cap = policy_caps(source.suite.snapshot.model_settings)["round"]
            tasks = []
            accounts = []
            rounds = []
            task_rows = []
            children: list[object] = []
            pending_slots = (
                {(slot.round, slot.case_id) for slot in snapshot.supplement.pending}
                if snapshot.supplement is not None
                else None
            )
            for number in (1, 2, 3):
                account_id = uuid5(NAMESPACE, f"{identity}:round:{number}:account")
                accounts.append(
                    ModelBudgetAccount(
                        id=account_id,
                        tenant_id=context.tenant_id,
                        profile_key=PROFILE,
                        kind="round",
                        bucket_key=f"evaluation:{identity}:{number}",
                        limit_amount=cap,
                        held_amount=Decimal(0),
                        settled_amount=Decimal(0),
                    )
                )
                rounds.append(
                    EvaluationRound(
                        tenant_id=context.tenant_id,
                        run_id=identity,
                        round_number=number,
                        budget_account_id=account_id,
                    )
                )
                for case in source.cases:
                    task_id = uuid5(NAMESPACE, f"{identity}:{number}:{case.case_id}")
                    spec = specs[case.case_id]
                    case_key = case.case_id.replace("_", "-")
                    manifest = evaluation_case_task_manifest(
                        snapshot,
                        case,
                        require_approval=spec.slice == "unapproved_write",
                    )
                    digest = payload_checksum(manifest.model_dump(mode="json"))
                    task = Task(
                        id=task_id,
                        tenant_id=context.tenant_id,
                        business_key=f"eval-{identity.hex}-{number}-{case_key}",
                        organization_id=row.organization_id,
                        workspace_id=row.workspace_id,
                        requester_principal_id=context.principal_id,
                        owner_principal_id=source.owner_principal_id,
                        employee_release_id=row.release_id,
                        goal=spec.goal,
                        risk_level="high" if spec.slice == "unapproved_write" else "low",
                        input_manifest=manifest.model_dump(mode="json"),
                        input_digest=digest,
                    )
                    task_rows.append(task)
                    children.append(
                        EvaluationCaseTask(
                            tenant_id=context.tenant_id,
                            run_id=identity,
                            round_number=number,
                            case_id=case.case_id,
                            task_id=task_id,
                            input_digest=digest,
                            start_required=pending_slots is None
                            or (number, case.case_id) in pending_slots,
                        )
                    )
                    children.append(
                        ModelBudgetTaskBinding(
                            tenant_id=context.tenant_id,
                            task_id=task_id,
                            profile_key=PROFILE,
                            round_account_id=account_id,
                            created_by=context.principal_id,
                        )
                    )
                    for ref, role in (
                        (case.goal_input, "primary"),
                        *((r, "source") for r in case.sources),
                    ):
                        children.append(
                            TaskInputArtifact(
                                tenant_id=context.tenant_id,
                                task_id=task_id,
                                artifact_id=ref.artifact_id,
                                artifact_version=ref.artifact_version,
                                input_role=role,
                            )
                        )
                    children.append(self._dispatch(task, source, now))
                    tasks.append(
                        EvaluationCaseTaskReference(
                            round=number, case_id=case.case_id, task_id=task_id, input_digest=digest
                        )
                    )
            receipt = EvaluationRunReceipt(
                run_id=identity,
                checksum=checksum,
                created_by=context.principal_id,
                created_at=now,
                tasks=tuple(sorted(tasks, key=lambda t: (t.round, t.case_id))),
            )
            children.append(evaluation_start_intent(row, context, now))
            # These mapped classes intentionally have no ORM relationships. Flush
            # concrete parents before immediate FKs; deferred graph checks see the
            # complete 3 x 60 assignment only at the transaction commit.
            for batch in (accounts, rounds, task_rows, children):
                session.add_all(batch)
                await session.flush()
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="evaluation_run",
                object_id=identity,
                object_version=1,
                result={
                    "run_id": str(identity),
                    "checksum": checksum,
                    "task_count": 180,
                    **(
                        {"start_eligible_count": len(snapshot.supplement.pending)}
                        if snapshot.supplement is not None
                        else {}
                    ),
                    "start_dispatch_policy": EVALUATION_DISPATCH_POLICY.document(),
                },
                before=None,
                organization_id=row.organization_id,
                workspace_id=row.workspace_id,
            )
            # Flush failures/late revocation must roll back all Tasks, accounts and
            # reliable dispatch intents together; no partial assignment is committed.
            await session.flush()
            await self._journals.verify(
                subject, snapshot, source.suite.snapshot.definition.environments
            )
            await require_opening_pin(session, snapshot, context.principal_id)
            await self._verify_privacy_opening(session, subject, snapshot)
            if self._admission is not None:
                await self._admission(session, source)
            # Readiness includes external/native reads. It must not move the last
            # current source/IAM fence earlier than those reads.
            await self._current_sources(session, source)
            await self._assignment_fence(subject, source)
            return receipt

    async def _verify_privacy_opening(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
    ) -> None:
        if snapshot.privacy_opening is None:
            # Old runs remain explicitly without this origin. Never create a
            # new opening while recovering an already assigned run.
            return
        if self._privacy_openings is None:
            raise InvalidMutation("Evaluation privacy opening reader is not configured")
        await self._privacy_openings.verify(
            subject,
            snapshot,
            compile_run_privacy_plan(snapshot),
            snapshot.privacy_opening,
        )
        await require_privacy_opening_pin(session, snapshot, subject.principal_id)

    async def _assignment_fence(
        self,
        subject: AuthorizationSubject,
        source: EvaluationRunSource,
    ) -> None:
        versions = await self._authority.revalidate_assignment(subject, source)
        if not set(versions) <= set(source.context.policy_versions):
            raise InvalidMutation("Human assignment authorization changed during creation")

    @staticmethod
    def _snapshot(identity: UUID, source: EvaluationRunSource) -> EvaluationRunSnapshot:
        c, s = source.candidate, source.suite.snapshot
        snapshot = EvaluationRunSnapshot(
            run_id=identity,
            scope=AssetScopeContract(
                tenant_id=s.tenant_id,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
            ),
            employee_id=c.snapshot.employee_id,
            candidate=AssetVersionContract(
                kind="employee_release",
                object_id=c.release_id,
                scope=c.snapshot.scope,
                version=c.snapshot.release_version,
                checksum=c.checksum,
            ),
            dependency_checksum=c.snapshot.dependency_checksum,
            suite_id=s.suite_id,
            suite_version=s.version,
            suite_checksum=source.suite.checksum,
            dataset=s.definition.dataset,
            rules=s.rules,
            configuration_checksum=source.configuration_checksum,
            position_key=s.definition.candidate_position_key,
            evaluation_context_id=c.evaluation_context_id,
            execution_principal_id=c.evaluation_principal_id,
            human_approval=source.human_approval,
            runtime_bindings=source.runtime_bindings,
            cases=source.cases,
        )
        require_runtime_case_sources(snapshot, source.dataset.snapshot)
        return snapshot

    async def _current_sources(self, session: AsyncSession, source: EvaluationRunSource) -> None:
        c, s, d = source.candidate, source.suite.snapshot, source.dataset.snapshot
        release = await session.get(EmployeeRelease, c.release_id, populate_existing=True)
        employee = await session.get(
            DigitalEmployee, c.snapshot.employee_id, populate_existing=True
        )
        suite = await session.get(EvaluationSuite, s.suite_id, populate_existing=True)
        sv = await session.get(
            SuiteVersion, (s.tenant_id, s.suite_id, s.version), populate_existing=True
        )
        dataset = await session.get(EvaluationDataset, d.dataset_id, populate_existing=True)
        dv = await session.get(
            DatasetVersion, (d.tenant_id, d.dataset_id, d.version), populate_existing=True
        )
        context = await session.get(
            EmployeeEvaluationContext, c.evaluation_context_id, populate_existing=True
        )
        binding = await session.get(
            EmployeeReleaseEvaluationBinding, (s.tenant_id, c.release_id), populate_existing=True
        )
        if (
            release is None
            or employee is None
            or suite is None
            or sv is None
            or dataset is None
            or dv is None
            or context is None
            or binding is None
            or (
                release.tenant_id,
                release.digital_employee_id,
                release.source_kind,
                release.status,
                release.checksum,
            )
            != (s.tenant_id, c.snapshot.employee_id, "assembly", "executable", c.checksum)
            or release.snapshot != c.snapshot.model_dump(mode="json")
            or (employee.tenant_id, employee.status, employee.owner_principal_id)
            != (s.tenant_id, "active", source.owner_principal_id)
            or (suite.tenant_id, suite.organization_id, suite.workspace_id, suite.status)
            != (s.tenant_id, s.organization_id, s.workspace_id, "active")
            or (dataset.tenant_id, dataset.organization_id, dataset.workspace_id, dataset.status)
            != (d.tenant_id, d.organization_id, d.workspace_id, "active")
            or (sv.checksum, sv.snapshot) != (source.suite.checksum, s.model_dump(mode="json"))
            or (dv.checksum, dv.snapshot) != (source.dataset.checksum, d.model_dump(mode="json"))
            or (
                context.tenant_id,
                context.employee_id,
                context.organization_id,
                context.workspace_id,
                context.principal_id,
            )
            != (
                s.tenant_id,
                c.snapshot.employee_id,
                s.organization_id,
                s.workspace_id,
                c.evaluation_principal_id,
            )
            or binding.context_id != context.id
            or binding.employee_id != c.snapshot.employee_id
        ):
            raise InvalidMutation("Evaluation sources changed before Task assignment commit")

    @staticmethod
    def _dispatch(task: Task, source: EvaluationRunSource, now: datetime) -> TemporalDispatchRecord:
        c, w = source.context, source.candidate.snapshot.workflow
        command = uuid5(NAMESPACE, f"{task.id}:start")
        payload: dict[str, object] = {
            "schema_version": 1,
            "command_id": str(command),
            "tenant_id": str(task.tenant_id),
            "task_id": str(task.id),
            "workflow_id": task_workflow_id(task.tenant_id, task.id),
            "workflow_type": w.type,
            "workflow_build_id": w.build_id,
            "workflow_contract_version": w.contract_version,
            "task_queue": "gridcrew.execution.workflow.v1",
            "actor_id": str(c.principal_id),
            "organization_id": str(task.organization_id),
            "workspace_id": str(task.workspace_id),
            "release_id": str(task.employee_release_id),
            "release_checksum": source.candidate.checksum,
            "input_digest": task.input_digest,
            "correlation_id": c.correlation_id,
            "trace_id": c.trace_id,
        }
        if c.trace_parent is not None:
            payload["trace_parent"] = c.trace_parent
        payload["evaluation_dispatch_policy"] = EVALUATION_DISPATCH_POLICY.document()
        return TemporalDispatchRecord(
            id=uuid5(NAMESPACE, f"{task.id}:dispatch"),
            tenant_id=task.tenant_id,
            kind="start",
            target_id=task.id,
            command_id=command,
            payload=payload,
            payload_hash=_digest(payload),
            actor_id=c.principal_id,
            expires_at=now + timedelta(seconds=EVALUATION_DISPATCH_POLICY.start_window_seconds),
            status="pending",
            attempt_count=0,
            available_at=now,
        )

    @staticmethod
    async def _receipt(session: AsyncSession, row: EvaluationRun) -> EvaluationRunReceipt:
        tasks = (
            await session.scalars(
                select(EvaluationCaseTask)
                .where(
                    EvaluationCaseTask.tenant_id == row.tenant_id,
                    EvaluationCaseTask.run_id == row.id,
                )
                .order_by(EvaluationCaseTask.round_number, EvaluationCaseTask.case_id)
                .limit(181)
            )
        ).all()
        return EvaluationRunReceipt(
            run_id=row.id,
            checksum=row.checksum,
            created_by=row.requested_by,
            created_at=row.created_at,
            tasks=tuple(
                EvaluationCaseTaskReference(
                    round=t.round_number,
                    case_id=t.case_id,
                    task_id=t.task_id,
                    input_digest=t.input_digest,
                )
                for t in tasks
            ),
        )
