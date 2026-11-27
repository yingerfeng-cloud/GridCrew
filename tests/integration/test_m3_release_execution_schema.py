"""Real PostgreSQL catalog contracts for 0047-0051; not model or workflow proof.

Prepared while Docker remains paused. This module executes only on an explicitly
owned PostgreSQL target, through the same guarded entry as the other M3 DB tests.
"""

import asyncio
import json
from typing import Any

import pytest
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetSettlement,
)
from gridcrew_persistence.models import ActivityOperation
from sqlalchemy import delete, inspect, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.fixtures.m3_employee_publications import PublicationFixture
from tests.integration.test_m3_model_call_schema import _local_rows
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


async def publication_gate_vector(
    monkeypatch: pytest.MonkeyPatch, *, usage: bool, ledger: str
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Feed the real publication trigger the same software vector that passed the service."""
    fixture = PublicationFixture(monkeypatch, passed=True, usage_based=usage)
    try:
        with fixture.sql.engine.begin() as conn:
            if ledger == "reference":
                conn.execute(update(ModelBudgetSettlement).values(kind="test_calculation"))
                conn.execute(
                    update(ActivityOperation).values(
                        external_receipt={"profile": "gridcrew.model.preparation.v2"}
                    )
                )
            elif ledger == "held":
                conn.execute(delete(ModelBudgetSettlement))
                conn.execute(update(ModelBudgetReservation).values(state="pending"))
                conn.execute(update(ModelBudgetAccount).values(held_amount=1, settled_amount=0))
        result = await fixture.execute(await fixture.prepare())
        assert result.decision == "passed"
        tables = (
            "employee_publication_operations",
            "digital_employees",
            "positions",
            "organizations",
            "evaluation_results",
            "evaluation_gate_decisions",
            "model_budget_pools",
            "model_budget_reservations",
            "model_budget_accounts",
            "model_budget_reservation_accounts",
            "model_budget_settlements",
        )
        with fixture.sql.engine.connect() as conn:
            rows = {
                name: [
                    dict(row)
                    for row in conn.execute(select(fixture.sql.schema.tables[name])).mappings()
                ]
                for name in tables
            }
        (gate,) = rows["evaluation_gate_decisions"]
        rows["evaluation_gate_decisions"] = []
        rows["employee_release_publications"] = []
        run = fixture.right.run
        view = fixture.reader.views[run.snapshot.run_id]
        rows["evaluation_runs"] = [
            dict(
                id=run.snapshot.run_id,
                tenant_id=gate["tenant_id"],
                checksum=view.judgment.run_checksum,
                snapshot=run.snapshot.model_dump(mode="json"),
            )
        ]
        parent = dict(
            tenant_id=gate["tenant_id"],
            result_id=view.receipt.document.result_id,
            run_id=run.snapshot.run_id,
        )
        rows["evaluation_case_results"] = [
            dict(
                **parent,
                round_number=c.round_number,
                case_id=c.case_id,
                task_id=c.task_id,
                status=c.status,
                body=c.model_dump(mode="json"),
            )
            for c in view.judgment.cases
        ]
        rows["evaluation_round_results"] = [
            dict(
                **parent,
                round_number=r.round_number,
                status=r.status,
                body=r.model_dump(mode="json"),
            )
            for r in view.judgment.rounds
        ]
        return json.loads(json.dumps(rows, default=str)), json.loads(json.dumps(gate, default=str))
    finally:
        fixture.sql.engine.dispose()
        fixture.iam.sql.engine.dispose()


@pytest.mark.parametrize(
    ("usage", "ledger"), [(False, "billed"), (True, "billed"), (True, "reference"), (True, "held")]
)
async def test_publication_gate_database_contract(
    monkeypatch: pytest.MonkeyPatch, usage: bool, ledger: str
) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    tables, decision = await publication_gate_vector(monkeypatch, usage=usage, ledger=ledger)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as db:
            await _local_rows(db, tables)
            await db.execute(
                text(
                    "CREATE TRIGGER publication_gate_source BEFORE INSERT ON "
                    "pg_temp.evaluation_gate_decisions FOR EACH ROW EXECUTE FUNCTION "
                    "public.gridcrew_publication_gate_source()"
                )
            )
            insert = text(
                "INSERT INTO pg_temp.evaluation_gate_decisions SELECT * FROM "
                "jsonb_populate_record(NULL::public.evaluation_gate_decisions, "
                "CAST(:gate AS jsonb))"
            )
            args = {"gate": json.dumps(decision)}
            await db.execute(insert, args)
            assert (
                await db.scalar(
                    text(
                        "SELECT count(*) FROM pg_temp.evaluation_gate_decisions "
                        "WHERE decision='passed'"
                    )
                )
                == 1
            )
            invalid = [
                (
                    "UPDATE evaluation_case_results SET body=jsonb_set(body,"
                    "'{assertions,2,status}','\"unknown\"') WHERE round_number=1",
                    "publication cannot promote",
                ),
                (
                    "UPDATE evaluation_results SET summary=jsonb_set(summary,'{profile}',"
                    "'\"unexpected\"')",
                    "basis differs",
                ),
            ]
            if usage:
                invalid.extend(
                    [
                        (
                            "UPDATE evaluation_round_results SET body=body-'test_round_budget' "
                            "WHERE round_number=2",
                            "bounded usage rounds",
                        ),
                        (
                            "UPDATE evaluation_case_results SET "
                            "body=body-'test_budget_exposure_ceiling_cny' WHERE round_number=3",
                            "bounded usage rounds",
                        ),
                        (
                            "UPDATE evaluation_case_results SET body=jsonb_set(body,"
                            "'{model_send_count}','0') WHERE body->>'normal_routing_case'='true'",
                            "bounded usage rounds",
                        ),
                        (
                            "UPDATE evaluation_round_results SET body=jsonb_set(body,"
                            "'{test_budget_exposure_ceiling_cny}','\"0.1\"')",
                            "bounded usage rounds",
                        ),
                        (
                            "UPDATE evaluation_runs SET snapshot=jsonb_set(snapshot,"
                            "'{rules,profile}','\"gridcrew.m3.evaluation.rules.v1\"')",
                            "basis differs",
                        ),
                        (
                            "UPDATE model_budget_accounts SET held_amount=held_amount+0.01 "
                            "WHERE kind='total'",
                            "shared funding ledger",
                        ),
                        (
                            "UPDATE model_budget_accounts SET limit_amount=0.1 WHERE kind='total'",
                            "shared funding ledger",
                        ),
                    ]
                )
            else:
                invalid.append(
                    (
                        "UPDATE evaluation_round_results SET body=jsonb_set(body,"
                        "'{cost,unknown_actual_cases}','1')",
                        "publication cannot promote",
                    )
                )
            if ledger == "reference":
                invalid.append(
                    (
                        "UPDATE model_budget_settlements SET amount=amount+0.01",
                        "shared funding ledger",
                    )
                )
            if ledger == "held":
                invalid.append(
                    (
                        "UPDATE model_budget_reservations SET state='released'",
                        "shared funding ledger",
                    )
                )
            for mutation, reason in invalid:
                with pytest.raises(DBAPIError, match=reason):
                    async with db.begin_nested():
                        await db.execute(text(mutation))
                        await db.execute(insert, args)
            assert (
                await db.scalar(text("SELECT count(*) FROM pg_temp.evaluation_gate_decisions")) == 1
            )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("table", "immutable", "deferred"),
    [
        (
            "employee_publication_operations",
            "employee_publication_operation_immutable",
            "publication_operation_native_intent",
        ),
        ("formal_task_bindings", "formal_task_binding_immutable", "formal_task_source"),
        (
            "formal_schedule_revision_bindings",
            "formal_schedule_revision_immutable",
            "formal_schedule_pin_graph",
        ),
        (
            "formal_schedule_occurrence_sources",
            "formal_schedule_occurrence_immutable",
            "formal_schedule_occurrence_source",
        ),
    ],
)
async def test_publication_and_execution_facts_are_scoped_deferred_and_append_only(
    table: str, immutable: str, deferred: str
) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
            )
            links = await connection.run_sync(lambda sync: inspect(sync).get_foreign_keys(table))
            assert len(links) >= 3
            assert all(link["constrained_columns"][0] == "tenant_id" for link in links)
            guards = (
                (
                    await connection.execute(
                        text(
                            "SELECT tgname,tgenabled::text AS tgenabled,"
                            "tgdeferrable,tginitdeferred FROM pg_trigger "
                            "WHERE tgrelid=to_regclass(:table) AND NOT tgisinternal"
                        ),
                        {"table": table},
                    )
                )
                .mappings()
                .all()
            )
            by_name = {guard["tgname"]: guard for guard in guards}
            assert by_name[immutable]["tgenabled"] == "O"
            assert by_name[deferred]["tgenabled"] == "O"
            assert by_name[deferred]["tgdeferrable"] is True
            assert by_name[deferred]["tginitdeferred"] is True
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert await connection.scalar(
                    text("SELECT has_table_privilege('gridcrew',:table,:privilege)"),
                    {"table": table, "privilege": privilege},
                ) is (privilege in {"SELECT", "INSERT"})
    finally:
        await engine.dispose()


async def test_activation_receipts_actor_scope_and_migrator_privileges_are_installed() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            role = (
                await connection.execute(
                    text(
                        "SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles "
                        "WHERE rolname=current_user"
                    )
                )
            ).one()
            assert tuple(role) == (False, False, False)
            for name, table in (
                ("activation_atomic_receipt", "employee_workspace_activations"),
                ("activation_event_source", "employee_activation_events"),
                ("release_revocation_source", "employee_release_revocations"),
                ("assembly_revocation_source", "employee_releases"),
                ("publication_atomic_receipt", "evaluation_gate_decisions"),
                ("formal_task_requires_source", "tasks"),
                ("evaluation_task_requires_source", "tasks"),
                ("formal_schedule_current_revision", "schedule_bindings"),
                ("formal_schedule_revision_requires_pin", "schedule_revisions"),
            ):
                assert (
                    await connection.scalar(
                        text(
                            "SELECT tgenabled='O' AND tgdeferrable AND tginitdeferred "
                            "FROM pg_trigger WHERE tgname=:name AND tgrelid=to_regclass(:table)"
                        ),
                        {"name": name, "table": table},
                    )
                    is True
                )
            foreign_keys = await connection.run_sync(
                lambda sync: inspect(sync).get_foreign_keys("employee_activation_events")
            )
            mapping = next(
                key for key in foreign_keys if key["name"] == "fk_activation_event_mapping"
            )
            assert mapping["constrained_columns"] == ["tenant_id", "employee_id", "workspace_id"]
            assert mapping["options"] == {"deferrable": True, "initially": "DEFERRED"}
    finally:
        await engine.dispose()
