"""Actual Run/query/IAM algorithms with explicit native and cost-envelope ports."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_cost_sources import (
    EvaluationCostReader,
    EvaluationCostSourceService,
    rollup_cost_cases,
)
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources

from tests.fixtures.m3_evaluation_cost_cohort import CostEnvelopePort
from tests.fixtures.m3_evaluation_costs import EvaluationCostFixture
from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture


@pytest.mark.parametrize("unknown", [False, True])
async def test_complete_three_round_rollup_never_fills_an_unknown_case_with_zero(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    unknown: bool,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    template = await x.read()
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(template, record)
    if unknown:
        port.unknown.add(record.receipt.tasks[0].task_id)
    result = rollup_cost_cases(record, port.all(x.f.native))
    assert len(result.cases) == 180 and len(result.rounds) == 3
    assert result.scope == "original_run_only_not_global_account_balances"
    assert result.total.unknown_actual_cases == int(unknown)
    assert result.total.confirmed_case_subtotal_cny == Decimal("1.79" if unknown else "1.80")
    assert result.total.actual_amount_cny == (None if unknown else Decimal("1.80"))
    assert template.estimated_amount_cny is not None
    assert result.total.estimated_amount_cny == template.estimated_amount_cny * 180
    assert result.assessment == "not_scored"


@pytest.mark.parametrize("damage", ["missing", "assignment", "duplicate_entry", "duplicate_call"])
async def test_rollup_rejects_omissions_reassignment_and_reused_source_identities(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    damage: str,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)
    cases = list(port.all(x.f.native))
    if damage == "missing":
        cases.pop()
    elif damage == "assignment":
        cases[0] = cases[0].model_copy(
            update={"models": cases[0].models.model_copy(update={"task_id": uuid4()})}
        )
    elif damage == "duplicate_entry":
        call = cases[1].calls[0]
        charge = call.charges[0]
        entry = charge.entries[0].model_copy(
            update={"entry_key": cases[0].calls[0].charges[0].entries[0].entry_key}
        )
        cases[1] = cases[1].model_copy(
            update={
                "calls": (
                    call.model_copy(
                        update={"charges": (charge.model_copy(update={"entries": (entry,)}),)}
                    ),
                )
            }
        )
    else:
        original = cases[0].calls[0]
        duplicate = (
            cases[1]
            .calls[0]
            .model_copy(
                update={
                    "call_id": original.call_id,
                    "operation_id": original.operation_id,
                    "reservation_id": original.reservation_id,
                }
            )
        )
        model = (
            cases[1]
            .models.calls[0]
            .model_copy(
                update={
                    "call_id": original.call_id,
                    "operation_id": original.operation_id,
                    "budget_reservation_id": original.reservation_id,
                }
            )
        )
        cases[1] = cases[1].model_copy(
            update={
                "calls": (duplicate,),
                "models": cases[1].models.model_copy(update={"calls": (model,)}),
            }
        )
    with pytest.raises(InvalidMutation):
        rollup_cost_cases(record, tuple(cases))


async def test_full_native_cost_service_reads_all_original_cases_twice_without_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_persistence.models import TemporalDispatchRecord

    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)
    service = EvaluationCostSourceService(f.boundaries._native, port, f.actual_authorization)
    result = await service.read_run(f.subject, f.identity)
    assert port.calls == 360 and f.native_reads == 720
    assert result.total.unknown_actual_cases == 0 and result.assessment == "not_scored"
    assert all(d.status == "pending" for d in f.rows[TemporalDispatchRecord])
    assert f.opening_reader.reads == 1 and not f.documents.attempts()


async def test_distinct_domain_objects_may_legitimately_share_a_uuid(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)
    cases = list(port.all(x.f.native))
    call = cases[0].calls[0]
    model = cases[0].models.calls[0]
    # Each table has its own independent identity domain. This is not reuse of
    # one ModelCall, settlement or billing entry across two Tasks.
    call = call.model_copy(update={"call_id": call.operation_id})
    model = model.model_copy(update={"call_id": model.operation_id})
    cases[0] = cases[0].model_copy(
        update={"calls": (call,), "models": cases[0].models.model_copy(update={"calls": (model,)})}
    )
    assert rollup_cost_cases(record, tuple(cases)).total.known_actual_cases == 180


async def test_case_cost_collection_detects_native_changes_after_sql_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)

    class NativePort:
        reads = 0

        async def read_case(self, *_: object) -> EvaluationCaseNativeSources:
            self.reads += 1
            source = x.f.native
            return (
                source
                if self.reads == 1
                else source.model_copy(
                    update={
                        "runs": (source.runs[0].model_copy(update={"history_checksum": "0" * 64}),)
                    }
                )
            )

    service = EvaluationCostSourceService(
        cast(EvaluationCaseNativeSourceService, NativePort()), x.reader, x.f.reader_authorization
    )
    with pytest.raises(InvalidMutation, match="Native source changed"):
        await service.read_case(
            x.f.collector, x.f.native.run_id, x.f.native.round_number, x.f.native.case_id
        )


async def test_running_native_task_never_reads_or_exports_cost_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    source = x.f.native.model_copy(
        update={
            "runs": (
                x.f.native.runs[0].model_copy(update={"status": "running", "closed_at": None}),
            )
        }
    )

    class NativePort:
        async def read_case(self, *_: object) -> EvaluationCaseNativeSources:
            return source

    class CostPort:
        async def read(self, *_: object) -> None:
            raise AssertionError("running Task must not export costs")

    service = EvaluationCostSourceService(
        cast(EvaluationCaseNativeSourceService, NativePort()),
        cast(EvaluationCostReader, CostPort()),
        x.f.reader_authorization,
    )
    with pytest.raises(InvalidMutation, match="closed native"):
        await service.read_case(x.f.collector, source.run_id, source.round_number, source.case_id)


@pytest.mark.parametrize("change", ["cost", "permission"])
async def test_full_cost_cohort_rejects_changes_between_its_two_reads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: str,
) -> None:
    x = await EvaluationCostFixture.create(monkeypatch)
    await x.attach_charge()
    f = await ClosingFixture.create(tmp_path)
    record = await f.query_service._read(f.subject, f.identity)
    port = CostEnvelopePort(await x.read(), record)

    def mutate(number: int, native: EvaluationCaseNativeSources) -> None:
        if number != 181:
            return
        if change == "cost":
            port.unknown.add(native.task_id)
        else:
            f.denied_actions.add("evidence:read")

    port.after_read = mutate
    service = EvaluationCostSourceService(f.boundaries._native, port, f.actual_authorization)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await service.read_run(f.subject, f.identity)


async def test_default_factory_uses_original_model_source_and_read_only_cost_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_config import Environment, Settings
    from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
    from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
    from gridcrew_worker_agent.evaluation_cost_sources import evaluation_cost_sources
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    monkeypatch.setattr(
        "gridcrew_worker_agent.evaluation_sources.S3ObjectStore", lambda _: SimpleNamespace()
    )
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:5432/fixture"),
        s3_access_key=SecretStr("test-access"),
        s3_secret_key=SecretStr("test-secret"),
    )
    engine = create_async_engine(settings.database_url.get_secret_value())
    service = evaluation_cost_sources(settings, engine, cast(Client, SimpleNamespace()))
    assert isinstance(service._costs, SqlEvaluationCostSources)
    assert isinstance(service._native._native, TemporalEvaluationHistoryReader)
    await engine.dispose()
