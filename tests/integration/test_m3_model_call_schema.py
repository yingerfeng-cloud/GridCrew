"""Real PG catalog guard inspection, not concurrency or supplier proof; pending Docker."""

import asyncio
import json
from functools import partial
from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import ReflectedForeignKeyConstraint
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration


def _input_graph_rows(version: int) -> dict[str, Any]:
    """Synthetic SQL values only; no native Task, model, IAM or complete count proof."""
    tenant, organization, workspace, call, evidence = (str(uuid4()) for _ in range(5))
    target = {"model": "synthetic-model", "target_key": "synthetic-test-target"}
    details: dict[str, Any] = {
        "profile": f"gridcrew.model.input-envelope.v{version}",
        "tenant_id": tenant,
        "call_id": call,
        "attempt": 1,
        "fence": 1,
        "request_hash": "a" * 64,
        "payload_checksum": "b" * 64,
        "captured_at": "2026-10-25T01:00:00Z",
    }
    measurement = {
        "request_hash": "a" * 64,
        "target": target,
        "messages_checksum": "d" * 64,
    }
    if version == 1:
        details["token_count"] = {
            **measurement,
            "includes_chat_framing": True,
            "input_token_upper_bound": 7000,
        }
    else:
        details["input_estimate"] = {
            **measurement,
            "profile": "gridcrew.model.visible-utf8-estimate.v1",
            "measurement": "estimated",
            "chat_framing": "unverified",
            "payload_checksum": "b" * 64,
            "estimator_checksum": "e" * 64,
            "visible_request_bytes": 19000,
            "estimated_input_tokens": 7000,
        }
    return {
        "b": {
            "tenant_id": tenant,
            "call_id": call,
            "input_evidence_id": evidence,
            "input_evidence_checksum": "c" * 64,
            "input_payload_checksum": "b" * 64,
            "snapshot": {"target": target},
        },
        "a": {
            "number": 1,
            "fence": 1,
            "sent_at": "2026-10-25T01:00:01Z",
            "lease_until": "2026-10-25T01:01:00Z",
        },
        "c": {
            "request_hash": "a" * 64,
            "request_body": {"max_input_tokens": 8000},
            "deadline": "2026-10-25T01:02:00Z",
        },
        "o": {
            "external_receipt": {
                "profile": "gridcrew.model.preparation.v2",
                "request_hash": "a" * 64,
                "messages_checksum": "d" * 64,
            }
        },
        "t": {"organization_id": organization, "workspace_id": workspace},
        "e": {
            "id": evidence,
            "organization_id": organization,
            "workspace_id": workspace,
            "source_kind": f"model_input_envelope_v{version}",
            "source": f"gridcrew.model-gateway.input.v{version}",
            "verification_status": "verified",
            "schema_version": version,
            "checksum": "c" * 64,
            "request_id": evidence,
            "data_time": "2026-10-25T01:00:00Z",
            "service_or_model_version": "synthetic-model",
            "verification_details": details,
        },
        "p": {"snapshot": {"definition": {"input_verification": "observed_usage_reference_v2"}}},
    }


async def _native_input_graph_rejects(rows: dict[str, Any]) -> bool:
    """Evaluate the installed trigger's exact predicate using native composite types.

    This is SQL content/clock validation; FK/transaction guards and the real
    Gateway remain separate tests. No alternate implementation of the predicate.
    """
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            body = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef("
                    "'gridcrew_model_input_binding_graph()'::regprocedure)"
                )
            )
            marker = "WHERE b.input_evidence_id IS NOT NULL AND "
            assert body.count(marker) == 1
            predicate = body.split(marker, 1)[1].split("\n    ) THEN", 1)[0].strip()
            tables = {
                "b": "model_call_send_bindings",
                "a": "model_call_attempts",
                "c": "model_calls",
                "o": "activity_operations",
                "t": "tasks",
                "e": "evidence",
                "p": "model_policy_versions",
            }
            sources = " CROSS JOIN ".join(
                f"jsonb_populate_record(NULL::{table}, CAST(:{alias} AS jsonb)) {alias}"
                for alias, table in tables.items()
            )
            result = await connection.scalar(
                text(
                    "SELECT " + predicate + " FROM " + sources  # noqa: S608 -- installed DDL, fixed tables
                ),
                {key: json.dumps(value) for key, value in rows.items()},
            )
            assert type(result) is bool
            return result
    finally:
        await engine.dispose()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "organization",
        "workspace",
        "call_id",
        "request_hash",
        "payload_checksum",
        "fence",
        "target",
        "max_tokens",
        "after_send",
        "lease_boundary",
        "deadline_boundary",
        "unverified",
        "source_kind",
        "source",
        "schema",
        "profile",
        "missing_tokens",
    ],
)
async def test_native_input_graph_preserves_counted_and_estimated_capture_checks(
    version: int,
    fault: str,
) -> None:
    rows = _input_graph_rows(version)
    evidence, details = rows["e"], rows["e"]["verification_details"]
    measurement = details["token_count" if version == 1 else "input_estimate"]
    if fault in {"organization", "workspace"}:
        evidence[fault + "_id"] = str(uuid4())
    elif fault == "call_id":
        details[fault] = str(uuid4())
    elif fault in {"request_hash", "payload_checksum"}:
        details[fault] = "f" * 64
    elif fault == "fence":
        details[fault] = 2
    elif fault == "target":
        measurement["target"] = {**measurement["target"], "model": "different-model"}
    elif fault == "max_tokens":
        rows["c"]["request_body"]["max_input_tokens"] = 6999
    elif fault in {"after_send", "lease_boundary", "deadline_boundary"}:
        at = (
            "2026-10-25T01:00:02Z"
            if fault == "after_send"
            else rows["c"]["deadline"]
            if fault == "deadline_boundary"
            else rows["a"]["lease_until"]
        )
        evidence["data_time"] = details["captured_at"] = at
        if fault != "after_send":
            rows["a"]["sent_at"] = at
        if fault == "deadline_boundary":
            rows["a"]["lease_until"] = "2026-10-25T01:03:00Z"
    elif fault == "unverified":
        evidence["verification_status"] = "unverified"
    elif fault == "source_kind":
        evidence["source_kind"] = "arbitrary_input"
    elif fault == "source":
        evidence["source"] = "arbitrary-input-source"
    elif fault == "schema":
        evidence["schema_version"] = 99
    elif fault == "profile":
        details["profile"] = "arbitrary-input-profile"
    elif fault == "missing_tokens":
        del measurement["input_token_upper_bound" if version == 1 else "estimated_input_tokens"]
    assert await _native_input_graph_rejects(rows) is (fault != "valid")


@pytest.mark.parametrize(
    "fault",
    [
        "policy",
        "preparation",
        "preparation_hash",
        "messages",
        "missing_messages",
        "estimate_payload",
        "measurement",
        "framing",
        "profile",
        "counter_field",
        "count_field",
        "zero",
        "fraction",
        "string",
        "bytes_zero",
        "bytes_overflow",
        "bytes_string",
        "missing_estimator",
        "invalid_estimator",
    ],
)
async def test_native_estimated_input_cannot_claim_counting_or_change_fixed_measurement(
    fault: str,
) -> None:
    rows = _input_graph_rows(2)
    details = rows["e"]["verification_details"]
    estimate = details["input_estimate"]
    if fault == "policy":
        rows["p"]["snapshot"]["definition"]["input_verification"] = "complete_chat_count_v1"
    elif fault == "preparation":
        rows["o"]["external_receipt"]["profile"] = "gridcrew.model.preparation.v1"
    elif fault == "preparation_hash":
        rows["o"]["external_receipt"]["request_hash"] = "f" * 64
    elif fault == "messages":
        estimate["messages_checksum"] = "f" * 64
    elif fault == "missing_messages":
        del estimate["messages_checksum"]
        del rows["o"]["external_receipt"]["messages_checksum"]
    elif fault == "estimate_payload":
        estimate["payload_checksum"] = "f" * 64
    elif fault == "measurement":
        estimate["measurement"] = "counted"
    elif fault == "framing":
        estimate["chat_framing"] = "verified"
    elif fault == "profile":
        estimate["profile"] = "unapproved-estimator"
    elif fault == "counter_field":
        estimate["includes_chat_framing"] = True
    elif fault == "count_field":
        details["token_count"] = {}
    elif fault in {"zero", "fraction", "string"}:
        estimate["estimated_input_tokens"] = {"zero": 0, "fraction": 1.5, "string": "7000"}[fault]
    elif fault in {"bytes_zero", "bytes_overflow", "bytes_string"}:
        estimate["visible_request_bytes"] = {
            "bytes_zero": 0,
            "bytes_overflow": 262145,
            "bytes_string": "19000",
        }[fault]
    elif fault == "missing_estimator":
        del estimate["estimator_checksum"]
    else:
        estimate["estimator_checksum"] = "invalid"
    assert await _native_input_graph_rejects(rows) is True


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("mutation", ["update", "delete", "convert"])
async def test_native_model_input_evidence_is_append_only_for_both_profiles(
    version: int,
    mutation: str,
) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        ids, _ = await _seed_task_source(engine)
        identity = uuid4()
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO evidence (id,tenant_id,source_kind,source,checksum,"
                    "verification_status,verification_details,schema_version,actor_id,"
                    "correlation_id,trace_id) "
                    "VALUES (:id,:tenant,:kind,'synthetic SQL input fixture',:checksum,'verified',"
                    "CAST(:details AS jsonb),:version,:actor,'sql-input-guard','sql-input-guard')"
                ),
                {
                    "id": identity,
                    "tenant": ids["tenant"],
                    "actor": ids["owner"],
                    "kind": "synthetic_sql_fixture"
                    if mutation == "convert"
                    else f"model_input_envelope_v{version}",
                    "version": version,
                    "checksum": "c" * 64,
                    "details": json.dumps({"profile": f"gridcrew.model.input-envelope.v{version}"}),
                },
            )
        # The original platform immutability trigger fires before the more
        # specific input trigger. Keep that existing protection intact.
        with pytest.raises(DBAPIError, match="immutable platform record cannot be changed"):
            async with engine.begin() as connection:
                if mutation == "delete":
                    await connection.execute(
                        text("DELETE FROM evidence WHERE id=:id"), {"id": identity}
                    )
                elif mutation == "convert":
                    await connection.execute(
                        text("UPDATE evidence SET source_kind=:kind WHERE id=:id"),
                        {"kind": f"model_input_envelope_v{version}", "id": identity},
                    )
                else:
                    await connection.execute(
                        text("UPDATE evidence SET checksum=:sha WHERE id=:id"),
                        {"sha": "d" * 64, "id": identity},
                    )
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT checksum FROM evidence WHERE id=:id"), {"id": identity}
                )
                == "c" * 64
            )
        # Invoke the installed input trigger independently on a temporary row,
        # so the earlier platform trigger cannot mask a missing v2 branch.
        # No public trigger is disabled, renamed or replaced by this test.
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "CREATE TEMP TABLE m3_input_append_probe (source_kind text,checksum text) "
                    "ON COMMIT DROP"
                )
            )
            await connection.execute(
                text(
                    "CREATE TRIGGER input_append_probe BEFORE UPDATE OR DELETE "
                    "ON m3_input_append_probe FOR EACH ROW "
                    "EXECUTE FUNCTION gridcrew_model_input_evidence_guard()"
                )
            )
            await connection.execute(
                text("INSERT INTO m3_input_append_probe VALUES (:kind,:sha)"),
                {
                    "kind": "synthetic_sql_fixture"
                    if mutation == "convert"
                    else f"model_input_envelope_v{version}",
                    "sha": "c" * 64,
                },
            )
            with pytest.raises(DBAPIError, match="model input Evidence is append only"):
                async with connection.begin_nested():
                    if mutation == "delete":
                        await connection.execute(text("DELETE FROM m3_input_append_probe"))
                    elif mutation == "convert":
                        await connection.execute(
                            text("UPDATE m3_input_append_probe SET source_kind=:kind"),
                            {"kind": f"model_input_envelope_v{version}"},
                        )
                    else:
                        await connection.execute(
                            text("UPDATE m3_input_append_probe SET checksum=:sha"),
                            {"sha": "d" * 64},
                        )
            assert (
                await connection.scalar(text("SELECT checksum FROM m3_input_append_probe"))
                == "c" * 64
            )
        if version == 2:
            module = import_module("migrations.versions.0060_m3_estimated_input_graph")
            with pytest.raises(DBAPIError, match="estimated input history prevents downgrade"):
                async with engine.begin() as connection:
                    await connection.execute(text(module.DOWNGRADE_GUARD))
    finally:
        await engine.dispose()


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
