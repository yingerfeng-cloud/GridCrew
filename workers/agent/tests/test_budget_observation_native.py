"""Real Temporal retry/Replay of the actual ledger; SQL/IAM/billing/blob sources are doubles.

The Workflow is an observation probe, not a new production billing or Task kernel.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
from gridcrew_temporal_workflows import DATA_CONVERTER
from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_persistence.model_budget import ReservationFact, SqlModelBudgetLedger
    from gridcrew_persistence.model_budget_models import ModelBudgetSettlement
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from tests.fixtures.m3_budget_observation import BudgetTelemetryProbe, budget_telemetry
    from tests.fixtures.m3_model_charges import ChargeFixture, charge_fixture

QUEUE = "m3-budget-observation-test"
CONFIRMED = "gridcrew.model.confirmed.cost"
SETTLED = "gridcrew.model.budget.settlements"


@workflow.defn(name="M3BudgetObservationProbe")
class BudgetObservationProbe:
    @workflow.run
    async def run(self) -> str:
        result: str = await workflow.execute_activity(
            "m3.budget.observation.settle",
            result_type=str,
            start_to_close_timeout=timedelta(seconds=5),
            schedule_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(maximum_attempts=2),
        )
        return result


class BudgetObservationActivities:
    def __init__(self, f: ChargeFixture, probe: BudgetTelemetryProbe, lose_response: bool) -> None:
        self.f, self.probe, self.lose_response = f, probe, lose_response
        self.attempts: list[int] = []

    @activity.defn(name="m3.budget.observation.settle")
    async def settle(self) -> str:
        attempt = activity.info().attempt
        self.attempts.append(attempt)
        # A test parent demonstrates that the emitted settlement span follows
        # its current native Activity context without adding IDs to metric labels.
        with self.probe.traces.get_tracer("gridcrew").start_as_current_span(
            "observation",
            attributes={
                "gridcrew.tenant_id": str(self.f.doc.scope.tenant_id),
                "gridcrew.task_id": str(self.f.doc.task_id),
                "gridcrew.operation_id": str(self.f.doc.operation_id),
            },
            record_exception=False,
            set_status_on_exception=False,
        ):
            result = await self.f.settle()
            assert isinstance(result, ReservationFact)
            if self.lose_response and attempt == 1:
                raise RuntimeError("Synthetic Activity response loss after committed charge")
            return result.state


@pytest.fixture
def budget_server_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@pytest.mark.integration
@pytest.mark.parametrize("lose_response", [False, True])
async def test_native_retry_and_strict_replay_do_not_recount_confirmed_charge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    budget_server_cache: str,
    lose_response: bool,
) -> None:
    f = await charge_fixture(monkeypatch)
    with budget_telemetry() as probe:
        f.ledger = SqlModelBudgetLedger(
            cast(async_sessionmaker[AsyncSession], f.sql),
            f.ledger._admission,
            observation=probe.observation,
        )
        actions = BudgetObservationActivities(f, probe, lose_response)
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER, download_dest_dir=budget_server_cache
        ) as env:
            async with Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[BudgetObservationProbe],
                activities=[actions.settle],
            ):
                handle = await env.client.start_workflow(
                    BudgetObservationProbe.run,
                    id="budget-observation-" + f.doc.operation_id.hex,
                    task_queue=QUEUE,
                )
                assert await asyncio.wait_for(handle.result(), timeout=20) == "settled"
                history = await handle.fetch_history()
            await asyncio.to_thread(
                _save_history, tmp_path / "budget-observation-history.json", history.to_json()
            )
            assert actions.attempts == ([1, 2] if lose_response else [1])
            assert len(f.sql.rows[ModelBudgetSettlement]) == 1
            assert probe.total(SETTLED) == 1 and probe.total(CONFIRMED) == pytest.approx(0.01)
            assert f.sql.inner.run.close_status == "cancelled"
            spans = probe.exporter.get_finished_spans()
            settlement = [span for span in spans if span.name == "gridcrew.model.budget.settled"]
            assert len(settlement) == 1 and settlement[0].parent is not None
            assert settlement[0].parent.span_id in {
                span.context.span_id
                for span in spans
                if span.name == "observation" and span.context is not None
            }
            assert dict(probe.points()[CONFIRMED][0].attributes or {}) == {
                "settlement_kind": "primary",
                "currency": "CNY",
            }
            before = (
                len(f.sql.rows[ModelBudgetSettlement]),
                probe.total(SETTLED),
                probe.total(CONFIRMED),
                len(probe.exporter.get_finished_spans()),
                f.sql.inner.blobs.reads,
                f.sql.inner.blobs.writes,
            )
            await Replayer(
                workflows=[BudgetObservationProbe], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert before == (
                len(f.sql.rows[ModelBudgetSettlement]),
                probe.total(SETTLED),
                probe.total(CONFIRMED),
                len(probe.exporter.get_finished_spans()),
                f.sql.inner.blobs.reads,
                f.sql.inner.blobs.writes,
            )


def _save_history(path: Path, history: str) -> None:
    path.write_text(history)
