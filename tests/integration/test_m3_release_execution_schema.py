"""Real PostgreSQL catalog contracts for 0047-0051; not model or workflow proof.

Prepared while Docker remains paused. This module executes only on an explicitly
owned PostgreSQL target, through the same guarded entry as the other M3 DB tests.
"""

import asyncio

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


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
