"""Original model funding/actual charge sources with current read rights; no money movement."""

import asyncio
import hashlib
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from importlib.resources import files
from uuid import UUID

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.evaluation_cohorts import V58_COST_VERIFIER, uses_v58_original_sources
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_costs import (
    EvaluationCaseCostSources,
    HistoricalBudgetAccount,
    HistoricalModelCostCall,
)
from gridcrew_contracts.evaluation_models import HistoricalModelCall
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import CEILINGS, money
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_cost_charges import historical_charge
from gridcrew_persistence.evaluation_cost_quotes import historical_cost_estimate
from gridcrew_persistence.evaluation_cost_reads import CostReads
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources, _Rows, _rows
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRound
from gridcrew_persistence.evaluation_test_costs import historical_test_calculation
from gridcrew_persistence.model_budget_accounts import (
    CALENDAR,
    PROFILE,
    SqlBoundModelBudgetAccounts,
)
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetSettlement,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_reference_quotes import PublicPriceCatalog
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.selected_permissions import require_current_actions


def cost_source_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_persistence",
                    (
                        "evaluation_cost_sources.py",
                        "evaluation_cost_reads.py",
                        "evaluation_cost_charges.py",
                        "evaluation_cost_quotes.py",
                        "evaluation_test_costs.py",
                        "model_reference_quotes.py",
                        "model_test_costs.py",
                        "evaluation_model_sources.py",
                        "model_charges.py",
                        "model_observation_documents.py",
                        "model_budget_accounts.py",
                        "selected_permissions.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "evaluation_costs.py",
                        "model_charges.py",
                        "model_preparation.py",
                        "model_reference_prices.py",
                        "model_test_costs.py",
                        "model_usage.py",
                    ),
                ),
                ("gridcrew_domain", ("model_prices.py", "model_budget.py")),
            )
            for name in names
        }
    )


def sum_costs(values: tuple[Decimal | None, ...]) -> Decimal | None:
    if not values or any(v is None for v in values):
        return None
    with localcontext() as precision:
        precision.prec = 60
        return sum((v for v in values if v is not None), Decimal("0"))


class SqlEvaluationCostSources:
    def __init__(
        self,
        models: SqlEvaluationModelSources,
        *,
        test_costs_enabled: bool = False,
        reference_prices: PublicPriceCatalog | None = None,
    ) -> None:
        self._models = models
        if test_costs_enabled is True and reference_prices is None:
            raise ValueError("Test cost reading requires its fixed reference price catalog")
        self._test_costs_enabled = test_costs_enabled
        self._reference_prices = reference_prices if test_costs_enabled is True else None

    async def _call(
        self,
        session: AsyncSession,
        state: CostReads,
        native: EvaluationCaseNativeSources,
        rows: _Rows,
        call: HistoricalModelCall,
        round_account_id: UUID,
    ) -> HistoricalModelCostCall:
        original = next(r for r in rows.calls if r.id == call.call_id)
        request = _request(original)
        c = request.context
        operation = await state.one(
            session,
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == call.operation_id,
            ),
        )
        if (
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.request_hash,
        ) != (
            c.owner_id,
            "model_call",
            "employee_release",
            c.release.object_id,
            request.request_hash,
        ):
            raise InvalidMutation(
                "Historical cost operation differs from its original Task/Release"
            )
        reservation = await state.one(
            session,
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == c.scope.tenant_id,
                ModelBudgetReservation.id == call.budget_reservation_id,
            ),
        )
        if (reservation.operation_id, reservation.request_hash) != (
            call.operation_id,
            call.request_hash,
        ):
            raise InvalidMutation("Historical cost reservation belongs to another call")
        money(reservation.amount)
        if not 0 < reservation.amount <= CEILINGS["task"] or reservation.state not in {
            "held",
            "pending",
            "settled",
            "released",
        }:
            raise InvalidMutation("Historical reservation has an invalid amount or state")
        links = await state.many(
            session,
            select(ModelBudgetReservationAccount)
            .where(
                ModelBudgetReservationAccount.tenant_id == c.scope.tenant_id,
                ModelBudgetReservationAccount.reservation_id == reservation.id,
            )
            .order_by(ModelBudgetReservationAccount.account_id),
            4,
        )
        accounts = tuple(
            [
                await state.one(
                    session,
                    select(ModelBudgetAccount).where(
                        ModelBudgetAccount.tenant_id == c.scope.tenant_id,
                        ModelBudgetAccount.id == link.account_id,
                    ),
                )
                for link in links
            ]
        )
        task = await state.one(
            session,
            select(Task).where(
                Task.tenant_id == state.subject.tenant_id, Task.id == native.task_id
            ),
        )
        SqlBoundModelBudgetAccounts._validate(accounts, task, round_account_id, dict(CEILINGS))
        attempts = []
        for attempt in call.attempts:
            binding = next(
                (
                    b
                    for b in rows.bindings
                    if (b.call_id, b.attempt_number) == (call.call_id, attempt.number)
                ),
                None,
            )
            send = ModelSendSnapshot.model_validate(binding.snapshot) if binding else None
            attempts.append(
                await historical_cost_estimate(
                    state,
                    session,
                    request,
                    operation,
                    attempt,
                    send,
                    reference_prices=self._reference_prices,
                )
            )
        sent = {a.number for a in call.attempts if a.sent_at is not None}
        daily = next(a.bucket_key for a in accounts if a.kind == "daily")
        if any(
            daily != f"daily:{a.sent_at.astimezone(CALENDAR).date().isoformat()}"
            for a in call.attempts
            if a.sent_at is not None
        ):
            raise InvalidMutation("Historical model send belongs to another funded calendar day")
        if bool(sent) != (reservation.sent_at is not None) or (
            sent and reservation.state == "released"
        ):
            raise InvalidMutation("Historical sent attempts differ from the reservation send fact")
        settlements = await state.many(
            session,
            select(ModelBudgetSettlement)
            .where(
                ModelBudgetSettlement.tenant_id == c.scope.tenant_id,
                ModelBudgetSettlement.reservation_id == reservation.id,
            )
            .order_by(ModelBudgetSettlement.created_at, ModelBudgetSettlement.id),
            64,
        )
        charges = []
        calculations = []
        unsent = [s for s in settlements if s.kind == "unsent_release"]
        if unsent:
            release = unsent[0]
            if (
                len(settlements) != 1
                or sent
                or reservation.state != "released"
                or (release.amount, release.evidence_id, release.proof_hash)
                != (Decimal("0"), None, request.request_hash)
                or (
                    release.created_at is None
                    or reservation.created_at is None
                    or not reservation.created_at <= release.created_at <= datetime.now(UTC)
                )
            ):
                raise InvalidMutation(
                    "Historical unsent release has an inconsistent original source"
                )
        elif reservation.state == "released":
            raise InvalidMutation("Released reservation has no original unsent release fact")
        for settlement in settlements:
            if settlement.kind == "unsent_release":
                continue
            if settlement.kind == "test_calculation":
                if self._test_costs_enabled is not True:
                    raise InvalidMutation("Historical test cost reading is disabled")
                calculations.append(
                    await historical_test_calculation(
                        state,
                        session,
                        native,
                        rows,
                        call,
                        request,
                        operation,
                        reservation,
                        settlement,
                        tuple(attempts),
                    )
                )
                continue
            charges.append(
                await historical_charge(
                    state, session, rows, call, request, reservation, settlement
                )
            )
        primaries = [p for p in charges if p.kind == "primary"]
        if (
            len(primaries) > 1
            or len(calculations) > 1
            or (charges and (not primaries or reservation.state != "settled"))
            or (reservation.state == "settled" and not primaries and not calculations)
        ):
            raise InvalidMutation(
                "Historical actual cost has no unique original primary settlement"
            )
        entry_keys = [e.entry_key for p in charges for e in p.entries]
        if len(entry_keys) != len(set(entry_keys)):
            raise InvalidMutation("Historical account billing entry is duplicated")
        covered = {e.attempt for p in charges for e in p.entries}
        if not covered <= sent or (primaries and {e.attempt for e in primaries[0].entries} != sent):
            raise InvalidMutation("Historical primary charge omits an original sent attempt")
        subtotal = sum_costs(tuple(p.amount_cny for p in charges))
        actual = Decimal("0") if unsent else subtotal if primaries and covered == sent else None
        estimate = sum_costs(
            tuple(a.estimated_amount_cny for a in attempts if a.send_checksum is not None)
        )
        if unsent:
            estimate = Decimal("0")
        return HistoricalModelCostCall.model_validate(
            {
                "call_id": call.call_id,
                "operation_id": call.operation_id,
                "reservation_id": reservation.id,
                "reservation_state": reservation.state,
                "reserved_amount_cny": reservation.amount,
                "accounts": tuple(
                    HistoricalBudgetAccount.model_validate(
                        {
                            "account_id": a.id,
                            "kind": a.kind,
                            "bucket_key": a.bucket_key,
                            "limit_cny": a.limit_amount,
                        }
                    )
                    for a in accounts
                ),
                "attempts": tuple(attempts),
                "charges": tuple(charges),
                **({"test_calculation": calculations[0]} if calculations else {}),
                "unknown_sent_attempts": tuple(sorted(sent - covered)),
                "actual_cost_status": "verified_unsent"
                if unsent
                else "recorded_complete"
                if actual is not None
                else "unknown",
                "actual_amount_cny": actual,
                "confirmed_subtotal_cny": subtotal,
                "estimated_amount_cny": estimate,
            }
        )

    async def read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
    ) -> EvaluationCaseCostSources:
        try:
            async with asyncio.timeout(180):
                return await self._read(subject, native)
        except ValueError:
            raise InvalidMutation("Historical cost contains invalid original source data") from None
        except TimeoutError:
            raise InvalidMutation("Historical cost read exceeded its source time bound") from None

    async def _read(
        self,
        subject: AuthorizationSubject,
        native: EvaluationCaseNativeSources,
    ) -> EvaluationCaseCostSources:
        models = await self._models.read(subject, native)
        if (
            models.run_id,
            models.run_checksum,
            models.round_number,
            models.case_id,
            models.task_id,
            models.native_source_checksum,
        ) != (
            native.run_id,
            native.run_checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            native_model_source_checksum(native),
        ):
            raise InvalidMutation("Historical costs belong to another native source")
        task = await self._models._authorize(subject, native)
        original_v58 = uses_v58_original_sources(native.run_id, native.run_checksum)
        state = CostReads(
            self._models,
            subject,
            AssetScopeContract(
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            ),
            original_v58=original_v58,
        )
        async with self._models._sessions() as session:
            assignment = await state.one(
                session,
                select(EvaluationCaseTask).where(
                    EvaluationCaseTask.tenant_id == subject.tenant_id,
                    EvaluationCaseTask.run_id == native.run_id,
                    EvaluationCaseTask.round_number == native.round_number,
                    EvaluationCaseTask.case_id == native.case_id,
                ),
            )
            round_row = await state.one(
                session,
                select(EvaluationRound).where(
                    EvaluationRound.tenant_id == subject.tenant_id,
                    EvaluationRound.run_id == native.run_id,
                    EvaluationRound.round_number == native.round_number,
                ),
            )
            binding = await state.one(
                session,
                select(ModelBudgetTaskBinding).where(
                    ModelBudgetTaskBinding.tenant_id == subject.tenant_id,
                    ModelBudgetTaskBinding.task_id == native.task_id,
                ),
            )
            if (
                assignment.task_id != native.task_id
                or binding.profile_key != PROFILE
                or binding.round_account_id != round_row.budget_account_id
            ):
                raise InvalidMutation(
                    "Historical cost changes the original evaluation round funding"
                )
            rows = await _rows(session, subject.tenant_id, native.task_id)
            source_checksum = rows.stamp()
            calls = tuple(
                [
                    await self._call(
                        session, state, native, rows, call, round_row.budget_account_id
                    )
                    for call in models.calls
                ]
            )
            keys = [
                e.entry_key for call in calls for charge in call.charges for e in charge.entries
            ]
            if len(keys) != len(set(keys)):
                raise InvalidMutation(
                    "A billing entry cannot be attributed to multiple logical calls"
                )
        if await self._models.read(subject, native) != models:
            raise InvalidMutation("Historical model sources changed during cost reads")
        async with self._models._sessions() as session:
            if (await _rows(session, subject.tenant_id, native.task_id)).stamp() != source_checksum:
                raise InvalidMutation("Original model rows changed during cost I/O")
            await state.recheck(session)
        if await self._models._authorize(subject, native) != task:
            raise InvalidMutation("Historical cost Task changed during source I/O")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        attributes = ResourceAttributes(
            task.owner_principal_id, task.execution.state if task.execution else "pending"
        )
        state.targets.extend(
            (AuthorizationRequest(action.value, kind, task.id, scope), attributes)
            for action, kind in (
                (Action.TASK_READ, "task"),
                (Action.EXECUTION_READ, "workflow_execution"),
            )
        )
        await require_current_actions(self._models._authorization, subject, tuple(state.targets))
        unresolved = bool(models.unresolved_cognition) or any(
            a.state == "pending" for r in native.runs for a in r.activities
        )
        return EvaluationCaseCostSources(
            models=models,
            calls=calls,
            verifier_checksum=(
                V58_COST_VERIFIER if original_v58 else cost_source_verifier_checksum()
            ),
            sql_source_checksum=payload_checksum(
                {"models": source_checksum, "cost": state.checksum()}
            ),
            actual_amount_cny=None
            if unresolved
            else sum_costs(tuple(c.actual_amount_cny for c in calls)),
            estimated_amount_cny=None
            if unresolved
            else sum_costs(tuple(c.estimated_amount_cny for c in calls)),
            test_calculated_amount_cny=None
            if unresolved or self._test_costs_enabled is not True
            else sum_costs(
                tuple(
                    c.test_calculation.amount_cny
                    if c.test_calculation is not None
                    else Decimal("0")
                    if c.actual_cost_status == "verified_unsent"
                    else None
                    for c in calls
                )
            ),
        )
