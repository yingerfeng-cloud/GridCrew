"""Explicit cost-envelope port for aggregation; not 180 collected model/account statements."""

import hashlib
from typing import Any
from uuid import UUID, uuid5

from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources


class CostEnvelopePort:
    def __init__(
        self, template: EvaluationCaseCostSources, record: EvaluationRunReadRecord
    ) -> None:
        self.template, self.record = template, record
        self.calls = 0
        self.after_read: Any = None
        self.unknown: set[UUID] = set()

    def make(self, native: EvaluationCaseNativeSources) -> EvaluationCaseCostSources:
        value = self.template.model_dump(mode="json")
        task = native.task_id
        mappings: dict[str, str] = {}
        model = self.template.models.calls[0]
        original = model.inputs.context
        target = native.runs[0].target
        for before, after in (
            (original.scope.tenant_id, target.tenant_id),
            (original.scope.organization_id, target.organization_id),
            (original.scope.workspace_id, target.workspace_id),
            (self.template.models.task_id, task),
        ):
            if before is not None and after is not None:
                mappings[str(before)] = str(after)
        for call in self.template.calls:
            for identity in (call.call_id, call.operation_id, call.reservation_id):
                mappings[str(identity)] = str(uuid5(task, str(identity)))
            if call.test_calculation is not None:
                for identity in (
                    call.test_calculation.settlement_id,
                    call.test_calculation.evidence_id,
                ):
                    mappings[str(identity)] = str(uuid5(task, str(identity)))
            for charge in call.charges:
                for identity in (charge.settlement_id, charge.evidence_id):
                    mappings[str(identity)] = str(uuid5(task, str(identity)))
                for entry in charge.entries:
                    mappings[entry.entry_key] = hashlib.sha256(
                        (str(task) + entry.entry_key).encode()
                    ).hexdigest()

        def rewrite(item: Any) -> Any:
            if isinstance(item, dict):
                return {k: rewrite(v) for k, v in item.items()}
            if isinstance(item, list):
                return [rewrite(v) for v in item]
            return mappings.get(item, item) if isinstance(item, str) else item

        value = rewrite(value)
        value["models"].update(
            run_id=str(native.run_id),
            run_checksum=native.run_checksum,
            round_number=native.round_number,
            case_id=native.case_id,
            task_id=str(task),
            native_source_checksum=native_model_source_checksum(native),
        )
        for call in value["models"]["calls"]:
            call["inputs"]["context"]["release"] = self.record.snapshot.candidate.model_dump(
                mode="json"
            )
        if task in self.unknown:
            value["actual_amount_cny"] = None
            value.pop("test_calculated_amount_cny", None)
            for call in value["calls"]:
                call.pop("test_calculation", None)
                call.update(
                    charges=[],
                    actual_amount_cny=None,
                    actual_cost_status="unknown",
                    confirmed_subtotal_cny=None,
                    reservation_state="held",
                    unknown_sent_attempts=[1],
                )
        return EvaluationCaseCostSources.model_validate(value)

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseCostSources:
        self.calls += 1
        if self.after_read:
            self.after_read(self.calls, native)
        return self.make(native)

    def all(
        self, native_template: EvaluationCaseNativeSources
    ) -> tuple[EvaluationCaseCostSources, ...]:
        result = []
        scope = self.record.snapshot.scope
        for a in sorted(self.record.receipt.tasks, key=lambda t: (t.round, t.case_id)):
            run = native_template.runs[0]
            target = run.target.model_copy(
                update={
                    "tenant_id": scope.tenant_id,
                    "organization_id": scope.organization_id,
                    "workspace_id": scope.workspace_id,
                    "task_id": a.task_id,
                }
            )
            native = native_template.model_copy(
                update={
                    "run_id": self.record.snapshot.run_id,
                    "run_checksum": self.record.receipt.checksum,
                    "round_number": a.round,
                    "case_id": a.case_id,
                    "task_id": a.task_id,
                    "runs": (run.model_copy(update={"target": target}),),
                }
            )
            result.append(self.make(native))
        return tuple(result)
