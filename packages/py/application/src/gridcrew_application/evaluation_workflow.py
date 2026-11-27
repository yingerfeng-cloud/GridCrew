"""Native collection use cases and reliable transport; no database evaluation scheduler."""

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_results import CaptureEvaluationResult
from gridcrew_contracts.evaluation_workflow import (
    EvaluationWorkflowClosing,
    EvaluationWorkflowProgress,
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
)

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application import evaluation_result_correction as correction
from gridcrew_application.dispatch import DispatchRunResult
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_journal_closings import (
    EvaluationJournalClosingService,
    journal_collection_id,
)
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_results import EvaluationResultAccess, EvaluationResultService
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.model_cost_collection import ClosedTaskCostCollector


@dataclass(frozen=True, slots=True)
class EvaluationWorkflowIntent:
    reference: EvaluationWorkflowReference
    subject: AuthorizationSubject
    expires_at: datetime
    acknowledged_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class EvaluationWorkflowStart:
    first_run_id: str


class EvaluationWorkflowIntents(Protocol):
    async def load(self, reference: EvaluationWorkflowReference) -> EvaluationWorkflowIntent: ...


class EvaluationWorkflowDispatches(EvaluationWorkflowIntents, Protocol):
    async def claim(
        self, worker_id: str, now: datetime, lease: timedelta, limit: int
    ) -> tuple[EvaluationWorkflowIntent, ...]: ...
    async def acknowledge(
        self, intent: EvaluationWorkflowIntent, worker_id: str, receipt: EvaluationWorkflowStart
    ) -> None: ...
    async def fail(self, intent: EvaluationWorkflowIntent, worker_id: str, code: str) -> None: ...


class EvaluationWorkflowStarter(Protocol):
    async def start_or_find(self, intent: EvaluationWorkflowIntent) -> EvaluationWorkflowStart: ...


def evaluation_collection_key(reference: EvaluationWorkflowReference) -> str:
    return f"evaluation-workflow-{reference.command_id.hex}"


def evaluation_closing_id(intent: EvaluationWorkflowIntent, *, interrupted: bool = False) -> UUID:
    key = evaluation_collection_key(intent.reference)
    prefix = "interrupted-source-" if interrupted else "exclusive-source-"
    return journal_collection_id(
        intent.subject,
        intent.reference.run_id,
        prefix + hashlib.sha256(key.encode()).hexdigest(),
    )


class EvaluationWorkflowAuthority:
    def __init__(
        self,
        access: EvaluationResultAccess,
        current_rules: EvaluationRuleReader,
        *,
        environment: str,
    ) -> None:
        self.access, self.current_rules = access, current_rules
        self.environment = environment

    async def require(
        self, intent: EvaluationWorkflowIntent, *, scoring: bool = False
    ) -> EvaluationRunReadRecord:
        if self.environment == "production":
            raise InvalidMutation("Synthetic evaluation orchestration is unavailable in production")
        reference = EvaluationWorkflowReference.model_validate(intent.reference.model_dump())
        record = await self.access.queries._read(intent.subject, reference.run_id)
        current = self.current_rules()
        if (
            reference.tenant_id != intent.subject.tenant_id
            or record.receipt.checksum != reference.run_checksum
            or record.receipt.created_by != intent.subject.principal_id
            or (
                record.snapshot.rules != current
                and not (scoring and correction.rules_match(record, current))
            )
        ):
            raise InvalidMutation("Evaluation orchestration requires its original Run and code")
        await self.access.require(intent.subject, record, write=True)
        return record


class EvaluationWorkflowService:
    def __init__(
        self,
        authority: EvaluationWorkflowAuthority,
        native: EvaluationCaseNativeSourceService,
        closings: EvaluationJournalClosingService,
        results: EvaluationResultService,
        *,
        closed_task_costs: ClosedTaskCostCollector | None = None,
    ) -> None:
        self.authority, self.native, self.closings, self.results = (
            authority,
            native,
            closings,
            results,
        )
        self.closed_task_costs = closed_task_costs

    async def observe(self, intent: EvaluationWorkflowIntent) -> EvaluationWorkflowProgress:
        async with asyncio.timeout(660):
            record = await self.authority.require(intent)
            required = required_evaluation_tasks(record)
            ready = True
            # Projections are used only to establish that native references exist.
            # Actual completion always comes from the complete native parent chain.
            for offset in (0, 60, 120):
                page = await self.authority.access.queries.cases(
                    intent.subject, record.snapshot.run_id, offset=offset, limit=60
                )
                if len(page.items) != 60 or page.run_checksum != record.receipt.checksum:
                    raise InvalidMutation("Evaluation orchestration requires all 180 assignments")
                for case in page.items:
                    if case.assignment.task_id not in required:
                        if (
                            case.execution_projection is not None
                            or case.dispatch_status != "pending"
                        ):
                            raise InvalidMutation(
                                "A retained source case was unexpectedly dispatched"
                            )
                        continue
                    if case.dispatch_status in {"rejected", "quarantined"}:
                        raise InvalidMutation("Original evaluation Task could not be dispatched")
                    if case.execution_projection is None:
                        ready = False
            if ready:
                history_bytes = events = 0
                for assignment in record.receipt.tasks:
                    if assignment.task_id not in required:
                        continue
                    source = await self.native.read_case(
                        intent.subject, record.snapshot.run_id, assignment.round, assignment.case_id
                    )
                    if (
                        source.run_id,
                        source.run_checksum,
                        source.round_number,
                        source.case_id,
                        source.task_id,
                    ) != (
                        record.snapshot.run_id,
                        record.receipt.checksum,
                        assignment.round,
                        assignment.case_id,
                        assignment.task_id,
                    ):
                        raise InvalidMutation("Native observation belongs to another assignment")
                    history_bytes += sum(r.history_bytes for r in source.runs)
                    events += sum(r.event_count for r in source.runs)
                    if history_bytes > 134217728 or events > 131072:
                        raise InvalidMutation("Native evaluation cohort exceeds its source bound")
                    final = source.runs[-1]
                    if (
                        final.status in {"running", "continued_as_new"}
                        or final.closed_at is None
                        or any(a.state == "pending" for r in source.runs for a in r.activities)
                    ):
                        ready = False
                    elif self.closed_task_costs is not None:
                        # Native closure is already established. Only accounting
                        # is collected here; the Task lifecycle remains untouched.
                        await self.closed_task_costs.collect(intent.subject, source.task_id)
            if await self.authority.require(intent) != record:
                raise InvalidMutation("Original evaluation changed while observing native parents")
            return EvaluationWorkflowProgress(reference=intent.reference, all_parents_closed=ready)

    async def close(self, intent: EvaluationWorkflowIntent) -> EvaluationWorkflowClosing:
        record = await self.authority.require(intent)
        interrupted = record.snapshot.supplement is not None
        receipt = await self.closings.collect_quiescent(
            intent.subject,
            record.snapshot.run_id,
            evaluation_collection_key(intent.reference),
            interrupted=interrupted,
        )
        if (
            receipt.run_id != record.snapshot.run_id
            or receipt.run_checksum != record.receipt.checksum
            or receipt.created_by != intent.subject.principal_id
            or receipt.collection_id != evaluation_closing_id(intent, interrupted=interrupted)
            or await self.authority.require(intent) != record
        ):
            raise InvalidMutation("Collected sources differ from original evaluation command")
        return EvaluationWorkflowClosing(
            reference=intent.reference, journal_collection_id=receipt.collection_id
        )

    async def save(
        self,
        intent: EvaluationWorkflowIntent,
        request: EvaluationWorkflowClosing,
        *,
        confirmed_rounds: tuple[JournalArchiveReference, ...] = (),
        on_round_saved: Callable[[tuple[JournalArchiveReference, ...]], None] | None = None,
        source_timeout_seconds: float = 4800,
    ) -> EvaluationWorkflowResult:
        record = await self.authority.require(intent, scoring=True)
        if (
            request.reference != intent.reference
            or request.journal_collection_id
            != evaluation_closing_id(intent, interrupted=record.snapshot.supplement is not None)
        ):
            raise InvalidMutation("Evaluation result cannot select different collection sources")
        result = await self.results.capture(
            intent.subject,
            CaptureEvaluationResult(
                run_id=record.snapshot.run_id, journal_collection_id=request.journal_collection_id
            ),
            correction.KEY
            if correction.correction_for(record, self.authority.current_rules()) is not None
            else evaluation_collection_key(intent.reference),
            confirmed_rounds=confirmed_rounds,
            on_round_saved=on_round_saved,
            source_timeout_seconds=source_timeout_seconds,
        )
        document = result.receipt.document
        if (
            document.run_id != record.snapshot.run_id
            or document.run_checksum != record.receipt.checksum
            or document.journal_collection_id != request.journal_collection_id
            or document.created_by != intent.subject.principal_id
            or await self.authority.require(intent, scoring=True) != record
        ):
            raise InvalidMutation("Saved result differs from original evaluation command")
        return EvaluationWorkflowResult(
            reference=intent.reference,
            journal_collection_id=request.journal_collection_id,
            result_id=document.result_id,
            result_checksum=document.result_checksum,
            evidence_id=result.receipt.evidence_id,
        )


class EvaluationWorkflowDispatchService:
    def __init__(
        self,
        store: EvaluationWorkflowDispatches,
        authority: EvaluationWorkflowAuthority,
        client: EvaluationWorkflowStarter,
        *,
        batch_size: int = 4,
        lease: timedelta = timedelta(seconds=60),
    ) -> None:
        self.store, self.authority, self.client = store, authority, client
        self.batch_size, self.lease = batch_size, lease

    async def run_once(self, worker_id: str) -> DispatchRunResult:
        intents = await self.store.claim(worker_id, datetime.now(UTC), self.lease, self.batch_size)
        acknowledged = retried = unknown = rejected = 0
        for original in intents:
            try:
                intent = await self.store.load(original.reference)
                if intent != original:
                    raise InvalidMutation("Persisted evaluation command changed after claim")
                if intent.expires_at <= datetime.now(UTC):
                    raise InvalidMutation("Evaluation workflow start command expired")
                await self.authority.require(intent)
                receipt = await self.client.start_or_find(intent)
                await self.store.acknowledge(intent, worker_id, receipt)
                acknowledged += 1
            except (AuthorizationDenied, InvalidMutation, ResourceNotFound, ValueError):
                await self.store.fail(original, worker_id, "rejected")
                rejected += 1
            except TimeoutError:
                await self.store.fail(original, worker_id, "outcome_unknown")
                unknown += 1
            except Exception:
                await self.store.fail(original, worker_id, "retry")
                retried += 1
        return DispatchRunResult(len(intents), acknowledged, retried, unknown, rejected)
