"""Execute the proposed graph on TEMP SQL vectors; no public business writes or models."""

import copy
import os
from datetime import UTC, datetime
from importlib import import_module
from uuid import UUID

import pytest
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput, EvaluationRun
from sqlalchemy import insert, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture

pytestmark = pytest.mark.integration
M = import_module("migrations.versions.0112_m3_review_claim_sources")


@pytest.mark.parametrize("version", [1, 2])
async def test_native_function_accepts_complete180_and_rejects_resealed_sources(
    version: int,
) -> None:
    url = os.environ.get("GRIDCREW_M3_S1_TEST_DATABASE_URL")
    if not url:
        pytest.skip("explicit M3 PostgreSQL test connection required")
    f = EvaluationRunSqlFixture()
    receipt = await f.writer.create(
        f.subject,
        f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin(version=version)}),
        "postgres-temporary-source-graph",
    )
    run = next(row for row in f.rows[EvaluationRun] if row.id == receipt.run_id)
    f.rows[EvaluationCaseInput] = [
        EvaluationCaseInput(
            tenant_id=run.tenant_id,
            dataset_id=run.dataset_id,
            dataset_version=run.dataset_version,
            case_id=case["case_id"],
            artifact_id=UUID(case["goal_input"]["artifact_id"]),
            artifact_version=case["goal_input"]["artifact_version"],
            checksum=case["goal_input"]["checksum"],
            preset_checksum=PRESET_CHECKSUM,
            created_by=run.requested_by,
            created_at=datetime.now(UTC),
        )
        for case in run.snapshot["cases"]
    ]
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            transaction = await c.begin()
            try:
                await c.exec_driver_sql("SET LOCAL statement_timeout='15s'")
                before = await c.scalar(text("SELECT count(*) FROM public.evaluation_runs"))
                function_before = await c.scalar(
                    text(
                        "SELECT prosrc FROM pg_proc "
                        "WHERE oid='public.gridcrew_evaluation_run_graph()'::regprocedure"
                    )
                )
                for model in f.rows:
                    table = model.__table__
                    assert table.schema is None and table.name.replace("_", "").isalnum()
                    await c.exec_driver_sql(
                        # Identifiers come only from the local ORM registry. These
                        # nullable TEMP vectors test this function, not other FKs.
                        f'CREATE TEMP TABLE "{table.name}" ON COMMIT DROP AS '  # noqa: S608
                        f'SELECT * FROM public."{table.name}" WITH NO DATA'
                    )
                for model, rows in f.rows.items():
                    # SQLAlchemy models are unqualified; prove each target resolves to TEMP.
                    temp = await c.scalar(
                        text(
                            "SELECT relnamespace=pg_my_temp_schema() FROM pg_class "
                            "WHERE oid=to_regclass(:name)"
                        ),
                        {"name": model.__tablename__},
                    )
                    assert temp
                    columns = set(model.__table__.columns.keys())
                    for row in rows:
                        await c.execute(
                            insert(model), {k: v for k, v in vars(row).items() if k in columns}
                        )
                await c.exec_driver_sql(
                    "CREATE FUNCTION pg_temp.review_claim_graph() RETURNS trigger "
                    "LANGUAGE plpgsql AS $body$" + M.updated_body() + "$body$"
                )
                await c.exec_driver_sql(
                    "CREATE TRIGGER review_claim_graph AFTER UPDATE ON pg_temp.evaluation_runs "
                    "FOR EACH ROW EXECUTE FUNCTION pg_temp.review_claim_graph()"
                )
                await c.execute(
                    text("UPDATE pg_temp.evaluation_runs SET checksum=checksum WHERE id=:id"),
                    {"id": run.id},
                )
                if version == 2:
                    for change in ("missing_claim", "same_hash_identity_swap", "mixed_pin"):
                        body = copy.deepcopy(run.snapshot)
                        case = next(
                            v for v in body["cases"] if v["case_id"] == "delivery_review-N02"
                        )
                        if change == "missing_claim":
                            case["sources"].pop()
                        elif change == "same_hash_identity_swap":
                            case["sources"][0], case["sources"][-1] = (
                                case["sources"][-1],
                                case["sources"][0],
                            )
                        else:
                            body["runtime_bindings"]["checksum"] = runtime_binding_pin().checksum
                        with pytest.raises(DBAPIError) as error:
                            async with c.begin_nested():
                                await c.execute(
                                    EvaluationRun.__table__.update()
                                    .where(EvaluationRun.id == run.id)
                                    .values(snapshot=body, checksum=payload_checksum(body))
                                )
                        assert getattr(error.value.orig, "sqlstate", None) == "23514"
                        message = str(error.value.orig)
                        assert (
                            "profile is not recognized"
                            if change == "mixed_pin"
                            else "cannot replace its actual input sources"
                        ) in message
                assert await c.scalar(text("SELECT count(*) FROM public.evaluation_runs")) == before
                assert (
                    await c.scalar(
                        text(
                            "SELECT prosrc FROM pg_proc "
                            "WHERE oid='public.gridcrew_evaluation_run_graph()'::regprocedure"
                        )
                    )
                    == function_before
                )
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
