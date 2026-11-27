"""Original Run/query/IAM and source-algorithm tests with explicit cohort envelopes.

The cohort envelopes are not 180 model executions, invoice observations or Tool
results. One template can be obtained from the real historical content algorithm
over its existing SQL/blob/model doubles; rebasing it tests joins, never runtime
acceptance. No real provider credentials or billing service are used.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationSubject
from gridcrew_application.capability_identity import nested_tool_request_hash
from gridcrew_application.evaluation_adjudications import EvaluationAdjudicationService
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.model_call_identity import model_operation_id, model_request_hash
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingReceipt,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationJournalReconciliation,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture
from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture


@dataclass
class JudgmentCasePort:
    native: EvaluationCaseNativeSources
    contents: EvaluationCaseContentSources
    costs: EvaluationCaseCostSources


class JudgmentFixture:
    f: ClosingFixture
    journal: EvaluationJournalReconciliation
    cases: dict[UUID, JudgmentCasePort]
    service: EvaluationAdjudicationService
    content_reads: int
    cost_reads: int
    journal_reads: int
    after_content: Callable[[int, EvaluationCaseNativeSources], None] | None
    after_cost: Callable[[int, EvaluationCaseNativeSources], None] | None
    after_journal: Callable[[int], None] | None
    original_journals: EvaluationJournalReconciliationService | None

    @classmethod
    async def create(
        cls,
        tmp_path: Path,
        *,
        original_journal: bool = False,
        rules: FrozenEvaluationRules | None = None,
        usage_based_enabled: bool = False,
    ) -> "JudgmentFixture":
        x = cls()
        x.f = await ClosingFixture.create(tmp_path, rules=rules)
        f = x.f
        record = await f.query_service._read(f.subject, f.identity)
        x.cases = {}
        for a in record.receipt.tasks:
            native = await f.boundaries._native.read_case(f.subject, f.identity, a.round, a.case_id)
            models = EvaluationCaseModelSources(
                run_id=f.identity,
                run_checksum=record.receipt.checksum,
                round_number=a.round,
                case_id=a.case_id,
                task_id=a.task_id,
                native_source_checksum=native_model_source_checksum(native),
                calls=(),
                unresolved_cognition=(),
            )
            contents = EvaluationCaseContentSources(
                capabilities=EvaluationCaseCapabilitySources(
                    decisions=EvaluationCaseDecisionSources(
                        models=models, rechecker_checksum="c" * 64, decisions=(), repairs=()
                    ),
                    sql_source_checksum="a" * 64,
                    registrations=(),
                    dispatches=(),
                    native_activities=(),
                    reserved_tool_operations=0,
                    exceeds_task_tool_limit=False,
                ),
                verifier_checksum="b" * 64,
                contents=(),
                pending_publication_registration_ids=(),
            )
            costs = EvaluationCaseCostSources(
                models=models,
                calls=(),
                verifier_checksum="d" * 64,
                sql_source_checksum="e" * 64,
                actual_amount_cny=None,
                estimated_amount_cny=None,
            )
            x.cases[a.task_id] = JudgmentCasePort(native, contents, costs)
        x.original_journals = None
        if original_journal:
            receipt = await f.closing.collect(f.subject, f.identity, "judgment-original-journal")
            reconciliation = await ReconciliationFixture.attach(f)
            reconciliation.service._requests = _RequestPort(x)
            x.original_journals = reconciliation.service
            x.journal = await reconciliation.service.reconcile(
                f.subject, f.identity, receipt.collection_id
            )
        else:
            from gridcrew_contracts.assembly import PayloadReference

            # Explicit archive-reference envelope only. It is never uploaded or
            # passed to the real stored-graph reader in these pure consumer tests.
            x.journal = EvaluationJournalReconciliation(
                closing=EvaluationJournalClosingReceipt(
                    collection_id=uuid4(),
                    run_id=f.identity,
                    run_checksum=record.receipt.checksum,
                    manifest=JournalArchiveReference(
                        artifact=PayloadReference(
                            artifact_id=uuid4(), artifact_version=1, checksum="a" * 64
                        ),
                        upload_evidence_id=uuid4(),
                        uploaded_by=f.subject.principal_id,
                        size_bytes=1,
                    ),
                    evidence_id=uuid4(),
                    link_id=uuid4(),
                    created_by=f.subject.principal_id,
                    created_at=f.stamp,
                ),
                collector_checksum="c" * 64,
                verifier_checksum="d" * 64,
                original_source_checksum="e" * 64,
                cases=x.request_sources(),
                entries=(),
                requests=(),
                unsettled_native_activities=0,
                service_journal_verification="all_observed_requests_matched",
            )
        x.content_reads = x.cost_reads = x.journal_reads = 0
        x.after_content = x.after_cost = x.after_journal = None
        x.service = EvaluationAdjudicationService(
            f.boundaries._native,
            x,
            _CostPort(x),
            x,
            f.actual_authorization,
            current_rules=(lambda: rules) if rules is not None else evaluation_rules,
            allow_usage_based=usage_based_enabled,
            privacy_openings=f.writer._privacy_openings,
        )
        return x

    def refresh_journal(self) -> None:
        self.journal = self.journal.model_copy(update={"cases": self.request_sources()})

    def request_sources(self) -> tuple[EvaluationCaseJournalRequests, ...]:
        return tuple(
            EvaluationCaseJournalRequests(
                run_id=p.native.run_id,
                run_checksum=p.native.run_checksum,
                round_number=p.native.round_number,
                case_id=p.native.case_id,
                task_id=p.native.task_id,
                native_source_checksum=native_model_source_checksum(p.native),
                sql_source_checksum=p.contents.capabilities.sql_source_checksum,
                content_source_checksum=payload_checksum(p.contents.model_dump(mode="json")),
                requests=(),
                tool_registration_ids=tuple(
                    r.registration_id
                    for r in p.contents.capabilities.registrations
                    if r.kind != "skill_run"
                ),
                unverified_registration_ids=(),
                unregistered_native_activities=0,
            )
            for p in self.cases.values()
        )

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseContentSources:
        self.content_reads += 1
        if self.after_content:
            self.after_content(self.content_reads, native)
        return self.cases[native.task_id].contents

    async def has_complete_window(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> bool:
        if self.original_journals is not None:
            return await self.original_journals.has_complete_window(subject, run_id, collection_id)
        assert (run_id, collection_id) == (self.f.identity, self.journal.closing.collection_id)
        return not self.journal.unstarted_task_ids

    async def reconcile(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> EvaluationJournalReconciliation:
        assert (subject.tenant_id, run_id, collection_id) == (
            self.f.subject.tenant_id,
            self.f.identity,
            self.journal.closing.collection_id,
        )
        self.journal_reads += 1
        if self.after_journal:
            self.after_journal(self.journal_reads)
        if self.original_journals is not None:
            self.journal = await self.original_journals.reconcile(subject, run_id, collection_id)
        return self.journal

    async def content_template(
        self, monkeypatch: pytest.MonkeyPatch, case_id: str = "source_cite-N01"
    ) -> tuple[JudgmentCasePort, EvaluationContentFixture]:
        original = await EvaluationContentFixture.create(monkeypatch)
        content = await original.collect()
        destination = next(
            p
            for p in self.cases.values()
            if p.native.round_number == 1 and p.native.case_id == case_id
        )
        n, m = destination.native, content.capabilities.decisions.models
        before, after = original.f.native.runs[0].target, n.runs[0].target
        mapping = {
            str(getattr(before, k)): str(getattr(after, k))
            for k in (
                "tenant_id",
                "organization_id",
                "workspace_id",
                "task_id",
                "execution_principal_id",
            )
        }
        input_replacements: list[tuple[dict[str, Any], dict[str, Any]]] = []

        def rewrite(value: Any) -> Any:
            if isinstance(value, dict):
                for source, replacement in input_replacements:
                    if value == source:
                        return replacement
                return {k: rewrite(v) for k, v in value.items()}
            if isinstance(value, list):
                return [rewrite(v) for v in value]
            return mapping.get(value, value) if isinstance(value, str) else value

        record = await self.f.query_service._read(self.f.subject, self.f.identity)
        for call in m.calls:
            source = call.inputs.model_dump(mode="json")
            rebound = rewrite(source)
            rebound["context"]["release"] = record.snapshot.candidate.model_dump(mode="json")
            inputs = ModelCallInputs.model_validate(rebound)
            input_replacements.append((source, inputs.model_dump(mode="json")))
            mapping.update(
                {
                    payload_checksum(source["context"]): payload_checksum(rebound["context"]),
                    call.inputs.context.release.checksum: inputs.context.release.checksum,
                    call.request_hash: model_request_hash(inputs),
                    str(call.operation_id): str(model_operation_id(inputs)),
                }
            )
        # The template now retains complete original capability requests. Rebind
        # their inputs and candidate identity together, then update every copy of
        # their derived request digest (including nested Tool registrations).
        # These remain declared source envelopes, never newly executed receipts.
        for activity in content.capabilities.native_activities:
            request = activity.original_request
            assert isinstance(request, TaskAgentStepRequest)
            rebound_request = TaskAgentStepRequest.model_validate(
                rewrite(request.model_dump(mode="json"))
            )
            mapping[task_step_request_checksum(request)] = task_step_request_checksum(
                rebound_request
            )
            for registration in content.capabilities.registrations:
                if (
                    registration.registration_id in activity.registration_ids
                    and registration.parent_skill_run_id is not None
                ):
                    nested = TaskAgentNestedToolRequest(
                        parent=request, tool=registration.capability
                    )
                    rebound_nested = TaskAgentNestedToolRequest.model_validate(
                        rewrite(nested.model_dump(mode="json"))
                    )
                    mapping[nested_tool_request_hash(nested)] = nested_tool_request_hash(
                        rebound_nested
                    )
        value = rewrite(content.model_dump(mode="json"))
        model = value["capabilities"]["decisions"]["models"]
        model.update(
            run_id=str(n.run_id),
            run_checksum=n.run_checksum,
            round_number=n.round_number,
            case_id=n.case_id,
            task_id=str(n.task_id),
            native_source_checksum=native_model_source_checksum(n),
        )
        destination.contents = EvaluationCaseContentSources.model_validate(value)
        model_source = destination.contents.capabilities.decisions.models
        assert len(m.calls) == 1 and len(model_source.calls) == 1
        call = model_source.calls[0]
        from gridcrew_contracts.evaluation_costs import (
            HistoricalBudgetAccount,
            HistoricalModelCostAttempt,
            HistoricalModelCostCall,
        )

        cost = HistoricalModelCostCall(
            call_id=call.call_id,
            operation_id=call.operation_id,
            reservation_id=call.budget_reservation_id,
            reservation_state="held",
            reserved_amount_cny=Decimal("1"),
            accounts=tuple(
                HistoricalBudgetAccount(
                    account_id=uuid5(n.task_id, kind),
                    kind=cast(Literal["total", "daily", "round", "task"], kind),
                    bucket_key=kind,
                    limit_cny=Decimal(limit),
                )
                for kind, limit in (
                    ("total", "500"),
                    ("daily", "100"),
                    ("round", "30"),
                    ("task", "1"),
                )
            ),
            attempts=tuple(
                HistoricalModelCostAttempt(
                    attempt=a.number,
                    send_checksum=a.send_checksum,
                    target_key=a.target_key,
                    response_status=a.observation_status,
                    usage=a.usage,
                    estimate_reason="evaluation.cost.port_unknown",
                )
                for a in call.attempts
            ),
            charges=(),
            unknown_sent_attempts=tuple(
                a.number for a in call.attempts if a.send_checksum is not None
            ),
            actual_cost_status="unknown",
            actual_amount_cny=None,
            confirmed_subtotal_cny=None,
            estimated_amount_cny=None,
        )
        destination.costs = EvaluationCaseCostSources(
            models=model_source,
            calls=(cost,),
            verifier_checksum="d" * 64,
            sql_source_checksum="e" * 64,
            actual_amount_cny=None,
            estimated_amount_cny=None,
        )
        self.refresh_journal()
        return destination, original


class _CostPort:
    def __init__(self, parent: JudgmentFixture) -> None:
        self.parent = parent

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseCostSources:
        x = self.parent
        x.cost_reads += 1
        if x.after_cost:
            x.after_cost(x.cost_reads, native)
        return x.cases[native.task_id].costs


class _RequestPort:
    def __init__(self, parent: JudgmentFixture) -> None:
        self.parent = parent

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseJournalRequests:
        return next(v for v in self.parent.request_sources() if v.task_id == native.task_id)
