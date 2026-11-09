"""Real owned PostgreSQL migration/rollback; no model, native Worker or provider calls."""

import asyncio
from typing import Any, cast

import pytest
from asyncpg import PostgresError  # type: ignore[import-untyped]
from gridcrew_application.model_calibration import CalibrationNativeVerifier
from gridcrew_model_gateway.calibration import encode_calibration_payload, observe_calibration
from gridcrew_persistence.model_calibration import SqlCalibrationStore
from gridcrew_persistence.model_observations import ObservationBlobs
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.integration.test_m3_model_budget import isolated_budget_database  # noqa: F401
from tests.integration.test_m3_model_calibration_registration import (
    NoExternalIO,
    _downgrade,
    counts,
    fixture,
)
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.test_m3_calibration_admission import authority
from tests.test_m3_terra_none import NONE, calibration_plan

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("isolated_budget_database")]


async def test_none_upgrade_is_required_and_new_history_prevents_destructive_downgrade() -> None:
    async with fixture(
        "0103_m3_citation_duty_suite", calibration_plan_override=calibration_plan()
    ) as (engine, store, plan, _):
        before = await counts(engine)
        with pytest.raises(DBAPIError, match="ck_calibration_target"):
            await store.register_plan(plan)
        assert await counts(engine) == before
        await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
        await store.register_plan(plan)
        registered = await counts(engine)
        assert registered["model_calibration_tasks"] == before["model_calibration_tasks"] + 2
        with pytest.raises(
            (DBAPIError, PostgresError), match="Terra none history prevents destructive downgrade"
        ):
            await asyncio.to_thread(_downgrade, owned_url(), "0103_m3_citation_duty_suite")
        assert await counts(engine) == registered


@pytest.mark.parametrize(
    "change",
    [{"thinking": "low"}, {"price_version": "openai-terra61-usd-budget-20261029-v1"}],
)
async def test_database_rejects_mixed_mode_or_price_and_rolls_back_every_registration(
    change: dict[str, Any],
) -> None:
    async with fixture(calibration_plan_override=calibration_plan()) as (engine, store, plan, auth):
        before = await counts(engine)
        tasks = tuple(
            entry.model_copy(update={"target": entry.target.model_copy(update=change)})
            if entry.target.target_key == NONE
            else entry
            for entry in plan.tasks
        )
        altered = plan.model_copy(update={"tasks": tasks})
        with pytest.raises(ValueError, match="explicit_current_run_enablement_required"):
            await store.register_plan(altered)
        assert await counts(engine) == before
        # Explicit test authorization for the altered bytes reaches the independent SQL guard.
        # It grants no provider/native I/O; the real application switch stays unchanged.
        altered_store = SqlCalibrationStore(
            async_sessionmaker(engine, expire_on_commit=False),
            authority(altered, auth),
            cast(CalibrationNativeVerifier, NoExternalIO()),
            cast(ObservationBlobs, NoExternalIO()),
            encode_calibration_payload,
            observe_calibration,
        )
        with pytest.raises(DBAPIError):
            await altered_store.register_plan(altered)
        assert await counts(engine) == before
        await store.register_plan(plan)
        assert (await counts(engine))["model_calibration_tasks"] == before[
            "model_calibration_tasks"
        ] + 2
