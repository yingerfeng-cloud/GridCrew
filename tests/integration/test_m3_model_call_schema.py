"""Real PG catalog guard inspection, not concurrency or supplier proof; pending Docker."""

import asyncio
from functools import partial

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import ReflectedForeignKeyConstraint
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


async def test_capability_registration_roots_have_independent_scoped_fk_and_immutable_guards() -> (
    None
):
    """Prepared native catalog check; no execution while Docker verification is deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for table, target in (
                ("skill_runs", "skill_versions"),
                ("tool_calls", "tool_versions"),
            ):
                links = await connection.run_sync(partial(_capability_keys, table=table))
                assert len(links) == (7 if table == "skill_runs" else 8)
                version = next(link for link in links if link["name"] == f"fk_{table}_version")
                assert version["referred_table"] == target
                assert all(link["constrained_columns"][0] == "tenant_id" for link in links)
                if table == "tool_calls":
                    parent = next(
                        link for link in links if link["name"] == "fk_tool_calls_parent_skill"
                    )
                    assert parent["referred_table"] == "skill_runs"
                    assert parent["constrained_columns"] == ["tenant_id", "parent_skill_run_id"]
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_skill_runs_graph','trg_skill_runs_guard',"
                        "'trg_tool_calls_graph','trg_tool_calls_guard','trg_capability_operation_guard')"
                    )
                )
            ).all()
            assert len(guards) == 5 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


async def test_file_dispatch_has_actual_attempt_graph_and_immutable_guards() -> None:
    """Prepared catalog check; not run while Docker/PostgreSQL validation is deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            links = await connection.run_sync(
                partial(_capability_keys, table="file_tool_dispatches")
            )
            assert len(links) == 4 and all(
                link["constrained_columns"][0] == "tenant_id" for link in links
            )
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN "
                        "('trg_file_tool_dispatch_graph','trg_file_tool_dispatch_guard',"
                        "'trg_file_tool_result_dispatch')"
                    )
                )
            ).all()
            assert len(guards) == 3 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


async def test_document_dispatch_has_actual_attempt_environment_and_immutable_guards() -> None:
    """Prepared only: no PostgreSQL run while the user defers Docker validation."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            links = await connection.run_sync(
                partial(_capability_keys, table="document_tool_dispatches")
            )
            assert len(links) == 4 and all(
                link["constrained_columns"][0] == "tenant_id" for link in links
            )
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN "
                        "('trg_document_tool_dispatch_graph','trg_document_tool_dispatch_guard',"
                        "'trg_document_tool_result_dispatch')"
                    )
                )
            ).all()
            assert len(guards) == 3 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


def _capability_keys(connection: Connection, *, table: str) -> list[ReflectedForeignKeyConstraint]:
    return inspect(connection).get_foreign_keys(table)


async def test_original_task_inputs_and_preparation_have_native_immutable_guards() -> None:
    """Prepared catalog verification, not executed while Docker/native DB tests are paused."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_task_agent_inputs_guard','trg_task_agent_preparation_guard',"
                        "'trg_task_agent_preparation_graph')"
                    )
                )
            ).all()
            assert len(rows) == 3 and all(row.tgenabled == "O" for row in rows)
    finally:
        await engine.dispose()


async def test_model_journal_has_concrete_scoped_references_and_enabled_guards() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            links = await connection.run_sync(lambda c: inspect(c).get_foreign_keys("model_calls"))
            by_name = {row["name"]: row for row in links}
            for name, target in (
                ("fk_model_call_operation", "activity_operations"),
                ("fk_model_call_budget", "model_budget_reservations"),
                ("fk_model_call_policy", "model_policy_versions"),
            ):
                assert by_name[name]["referred_table"] == target
                assert by_name[name]["constrained_columns"][0] == "tenant_id"
            key = await connection.run_sync(
                lambda c: inspect(c).get_pk_constraint("model_call_attempts")
            )
            assert key["constrained_columns"] == ["tenant_id", "call_id", "number"]
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_model_calls_guard','trg_model_calls_graph',"
                        "'trg_model_call_attempts_guard','trg_model_call_attempts_graph',"
                        "'trg_model_call_receipts_guard','trg_model_call_receipts_graph')"
                    )
                )
            ).all()
            assert len(guards) == 6 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


async def test_model_send_binding_has_exact_attempt_fk_and_append_only_guards() -> None:
    """Prepared native catalog/upgrade coverage; not run while Docker is paused."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            links = await connection.run_sync(
                lambda c: inspect(c).get_foreign_keys("model_call_send_bindings")
            )
            link = next(row for row in links if row["name"] == "fk_model_send_binding_attempt")
            assert link["referred_table"] == "model_call_attempts"
            assert link["constrained_columns"] == ["tenant_id", "call_id", "attempt_number"]
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_model_send_binding_guard','trg_model_send_binding_graph',"
                        "'trg_model_attempt_send_binding_graph')"
                    )
                )
            ).all()
            assert len(guards) == 3 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


async def test_model_input_evidence_has_scoped_fk_and_native_immutable_guards() -> None:
    """Prepared catalog check only; Docker/native execution remains deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            links = await connection.run_sync(
                lambda c: inspect(c).get_foreign_keys("model_call_send_bindings")
            )
            link = next(row for row in links if row["name"] == "fk_model_send_input_evidence")
            assert link["referred_table"] == "evidence"
            assert link["constrained_columns"] == ["tenant_id", "input_evidence_id"]
            columns = await connection.run_sync(
                lambda c: inspect(c).get_columns("model_call_send_bindings")
            )
            by_name = {row["name"]: row for row in columns}
            for name in ("input_evidence_id", "input_evidence_checksum", "input_payload_checksum"):
                assert by_name[name]["nullable"]
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_model_send_input_graph','trg_model_attempt_input_graph',"
                        "'trg_model_input_evidence_graph','trg_model_input_evidence_guard')"
                    )
                )
            ).all()
            assert len(guards) == 4 and all(row.tgenabled == "O" for row in guards)
    finally:
        await engine.dispose()


async def test_capability_attempts_have_concrete_run_refs_and_deferred_counter_guards() -> None:
    """Prepared catalog check; not executed during Docker/native DB deferment."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for table in ("skill_attempts", "tool_call_attempts"):
                links = await connection.run_sync(partial(_capability_keys, table=table))
                assert len(links) == (3 if table == "skill_attempts" else 4) and all(
                    link["constrained_columns"][0] == "tenant_id" for link in links
                )
                if table == "tool_call_attempts":
                    parent = next(
                        link for link in links if link["name"] == "fk_tool_attempts_parent_skill"
                    )
                    assert parent["referred_table"] == "skill_attempts"
                    assert parent["constrained_columns"] == ["tenant_id", "parent_skill_attempt_id"]
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled,tgdeferrable,tginitdeferred "
                        "FROM pg_trigger WHERE tgname IN ("
                        "'trg_skill_attempts_graph','trg_tool_attempts_graph','trg_skill_attempts_guard',"
                        "'trg_tool_attempts_guard','trg_skill_attempts_counter','trg_tool_attempts_counter',"
                        "'trg_capability_counter_guard')"
                    )
                )
            ).all()
            assert len(guards) == 7 and all(row.tgenabled == "O" for row in guards)
            assert all(
                row.tgdeferrable and row.tginitdeferred
                for row in guards
                if row.tgname in {"trg_skill_attempts_counter", "trg_tool_attempts_counter"}
            )
    finally:
        await engine.dispose()


async def test_capability_results_have_scoped_output_graph_and_atomic_evidence_guard() -> None:
    """Prepared native catalog check; Docker/PostgreSQL validation remains deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for table in ("skill_run_results", "tool_call_results"):
                links = await connection.run_sync(partial(_capability_keys, table=table))
                assert len(links) == 7 and all(
                    link["constrained_columns"][0] == "tenant_id" for link in links
                )
            guards = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgenabled::text AS tgenabled,tgdeferrable,tginitdeferred "
                        "FROM pg_trigger "
                        "WHERE tgname IN ("
                        "'trg_skill_run_results_graph','trg_tool_call_results_graph','trg_skill_run_results_guard',"
                        "'trg_tool_call_results_guard','trg_capability_result_evidence_guard','trg_capability_result_evidence_graph')"
                    )
                )
            ).all()
            assert len(guards) == 6 and all(row.tgenabled == "O" for row in guards)
            deferred = next(
                row for row in guards if row.tgname == "trg_capability_result_evidence_graph"
            )
            assert deferred.tgdeferrable and deferred.tginitdeferred
    finally:
        await engine.dispose()
