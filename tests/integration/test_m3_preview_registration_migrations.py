"""Actual installed PostgreSQL trigger over typed temporary source-table ports.

These SQL counterexamples do not establish the public FK graph, live Temporal
proof, a model response, a preview HTTP request, or publication permission.
"""

from __future__ import annotations

import asyncio
import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_models import ToolCall
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.fixtures.m3_publication_previews import PreviewFixture
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration

MIGRATION = import_module("migrations.versions.0087_m3_preview_registration_graph")
REPLACEMENT = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def _json_row(row: Any) -> dict[str, Any]:
    return {item.key: getattr(row, item.key) for item in inspect(type(row)).column_attrs}


async def _preview_rows(
    monkeypatch: pytest.MonkeyPatch, *, workspace_environment: bool = False
) -> dict[str, Any]:
    """Produce the original store's request/registration without HTTP or model I/O."""
    fixture = await PreviewFixture.create(monkeypatch)
    await fixture.base.plan_reader.read(
        fixture.base.decision_request, native_activity_id="m3-plan-1-initial-plan"
    )
    await fixture.store.prepare(fixture.request)
    base = fixture.base
    rows: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, tuple[Any, ...]]] = set()

    def add(row: Any) -> None:
        mapper = inspect(type(row))
        identity = (
            type(row).__tablename__,
            tuple(getattr(row, key.key) for key in mapper.primary_key),
        )
        if identity not in seen:
            seen.add(identity)
            rows.setdefault(type(row).__tablename__, []).append(_json_row(row))

    for original_row in (base.task, base.release, base.chain, base.run, base.call, base.operation):
        add(original_row)
    for recorded_row in (
        *base.receipts,
        *base.evidence.values(),
        *base.subject_operations.values(),
    ):
        add(recorded_row)
    for model, values in fixture.database.rows.items():
        if model.__tablename__ not in {"audit_events", "outbox_events"}:
            for generated_row in values:
                add(generated_row)
    for version in base.d.records.values():
        reference = version.reference
        if reference.kind.value not in {"skill", "tool", "connector"}:
            continue
        name = reference.kind.value
        rows.setdefault(name + "_versions", []).append(
            {
                "tenant_id": reference.scope.tenant_id,
                "object_id": reference.object_id,
                "version": reference.version,
                "checksum": reference.checksum,
                "snapshot": version.snapshot_payload(),
            }
        )
        parent = await fixture.registry.get_object(
            base.d.subject, reference.kind, reference.object_id
        )
        rows.setdefault(name + "s", []).append(
            {
                "tenant_id": parent.tenant_id,
                "id": parent.id,
                "organization_id": parent.organization_id,
                "workspace_id": parent.workspace_id,
                "status": parent.status,
                "current_version": parent.current_version,
            }
        )
    environment = fixture.environment
    definition = environment.snapshot.definition
    rows["connector_environments"] = [
        {
            "tenant_id": environment.object.tenant_id,
            "id": environment.object.id,
            "organization_id": environment.object.organization_id,
            "workspace_id": environment.object.workspace_id,
            "status": environment.object.status,
            "current_version": environment.reference.version,
        }
    ]
    rows["connector_environment_bindings"] = [
        {
            "tenant_id": environment.reference.scope.tenant_id,
            "object_id": environment.reference.object_id,
            "version": environment.reference.version,
            "checksum": environment.reference.checksum,
            "snapshot": environment.snapshot.model_dump(mode="json"),
            "connector_id": definition.connector.reference.object_id,
            "connector_version": definition.connector.reference.version,
            "endpoint_allowlist": list(definition.target.endpoint_allowlist),
            "endpoint_allowlist_checksum": definition.endpoint_allowlist_checksum,
            "credential_ref": definition.target.credential_ref,
        }
    ]
    registration = rows.pop(ToolCall.__tablename__)[0]
    assert registration["snapshot"] == fixture.request.model_dump(mode="json")
    assert fixture.credential_calls == 0
    ports = {"new_row": registration, "sources": rows}
    if workspace_environment:
        # Explicit SQL scope ports only. ReleaseDependencyManifest currently
        # requires organization-only dependency references, so this case does
        # not claim that the complete public release can be constructed.
        workspace = str(rows["tasks"][0]["workspace_id"])
        rows["connector_environment_bindings"][0]["snapshot"]["scope"]["workspace_id"] = workspace
        rows["connector_environments"][0]["workspace_id"] = workspace
        return _rebind_environment_ports(ports)
    return ports


async def _temporary_trigger_ports(connection: AsyncConnection) -> None:
    """Execute the installed trigger itself; source rows have no public FKs."""
    body = await connection.scalar(
        text(
            "SELECT prosrc FROM pg_proc "
            "WHERE oid='public.gridcrew_capability_registration_graph()'::regprocedure"
        )
    )
    assert body == MIGRATION.updated_bodies()[MIGRATION.FUNCTIONS[0]]
    # Every relation is a fixed migrated table, copied only as a typed SQL port.
    # No public data is copied, updated or deleted by these temporary tables.
    relations = (
        "activity_operations",
        "artifacts",
        "artifact_versions",
        "connector_environments",
        "connector_environment_bindings",
        "connectors",
        "connector_versions",
        "evidence",
        "employee_releases",
        "model_calls",
        "model_call_receipts",
        "permission_policy_versions",
        "skill_runs",
        "skill_versions",
        "skills",
        "task_input_artifacts",
        "tasks",
        "tool_calls",
        "tools",
        "tool_versions",
        "workflow_execution_chains",
        "workflow_execution_runs",
        "workspaces",
    )
    await connection.exec_driver_sql("SET LOCAL search_path TO pg_temp, public")
    for name in relations:
        await connection.exec_driver_sql(
            f"CREATE TEMP TABLE {name} ON COMMIT DROP AS "  # noqa: S608 -- fixed table names
            f"SELECT * FROM public.{name} WITH NO DATA"
        )
    await connection.exec_driver_sql(
        "CREATE TRIGGER preview_registration_port BEFORE INSERT ON pg_temp.tool_calls "
        "FOR EACH ROW EXECUTE FUNCTION public.gridcrew_capability_registration_graph()"
    )


async def _insert_preview_port(connection: AsyncConnection, ports: dict[str, Any]) -> None:
    for name, rows in ports["sources"].items():
        # Names originate only in the concrete mapped fixture rows above.
        assert name in inspectable_source_tables()
        await connection.execute(
            text(
                f"INSERT INTO pg_temp.{name} "  # noqa: S608 -- checked fixed table names
                f"SELECT * FROM jsonb_populate_recordset(NULL::public.{name},CAST(:rows AS jsonb))"
            ),
            {"rows": json.dumps(rows, default=str)},
        )
    await connection.execute(
        text(
            "INSERT INTO pg_temp.tool_calls SELECT * FROM "
            "jsonb_populate_record(NULL::public.tool_calls,CAST(:row AS jsonb))"
        ),
        {"row": json.dumps(ports["new_row"], default=str)},
    )


async def _assert_installed_preview_reference_vector(
    connection: AsyncConnection, ports: dict[str, Any]
) -> None:
    """Execute the installed mixed operators with concrete JSON operands and types."""
    body = await connection.scalar(
        text(
            "SELECT prosrc FROM pg_proc WHERE "
            "oid='public.gridcrew_capability_registration_graph()'::regprocedure"
        )
    )
    expressions = re.findall(
        r"jsonb_build_array\(t\.input_manifest->'goal_input'\)\s*\|\|\s*"
        r"(?:\(t\.input_manifest->'sources'\)|t\.input_manifest->'sources')",
        body,
    )
    assert len(expressions) == 1
    actual = await connection.scalar(
        text(
            "SELECT "  # noqa: S608 -- bounded exact installed expression in owned test DB
            + expressions[0]
            + " FROM (SELECT CAST(:manifest AS jsonb) AS input_manifest) t"
        ),
        {"manifest": json.dumps(ports["sources"]["tasks"][0]["input_manifest"])},
    )
    expected = ports["new_row"]["snapshot"]["opening"]["decision"]["inputs"]["input_references"]
    assert actual == expected
    removals = re.findall(r"\(\(n->'descriptor'\) - 'reference'::text\)", body)
    assert len(removals) == 2
    nodes = ports["sources"]["employee_releases"][0]["snapshot"]["dependency_manifest"]["nodes"]
    tool = next(
        node
        for node in nodes
        if node["descriptor"]["reference"]["object_id"] == str(ports["new_row"]["capability_id"])
    )
    connector = next(node for node in nodes if node["descriptor"] == tool["dependencies"][0])
    for removal, node in zip(removals, (tool, connector), strict=True):
        expected_descriptor = {
            key: value for key, value in node["descriptor"].items() if key != "reference"
        }
        actual_descriptor = (
            await connection.execute(
                text(
                    "SELECT "  # noqa: S608 -- bounded exact installed expression in owned DB
                    + removal
                    + ",pg_typeof("
                    + removal
                    + ")::text FROM (SELECT CAST(:node AS jsonb) AS n) source"
                ),
                {"node": json.dumps(node)},
            )
        ).one()
        assert actual_descriptor == (expected_descriptor, "jsonb")


def inspectable_source_tables() -> frozenset[str]:
    return frozenset(
        {
            "activity_operations",
            "connector_environments",
            "connector_environment_bindings",
            "connectors",
            "connector_versions",
            "employee_releases",
            "evidence",
            "model_calls",
            "model_call_receipts",
            "permission_policy_versions",
            "skills",
            "skill_versions",
            "tasks",
            "tools",
            "tool_versions",
            "workflow_execution_chains",
            "workflow_execution_runs",
            "workspaces",
        }
    )


async def test_0087_installed_preview_trigger_accepts_original_generated_source_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real PostgreSQL branch execution; explicit typed source ports, no public FK claim."""
    ports = await _preview_rows(monkeypatch)
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await _temporary_trigger_ports(connection)
            await _assert_installed_preview_reference_vector(connection, ports)
            await _insert_preview_port(connection, ports)
            assert await connection.scalar(text("SELECT count(*) FROM pg_temp.tool_calls")) == 1
            await connection.rollback()
    finally:
        await engine.dispose()


def _damaged_preview(ports: dict[str, Any], fault: str) -> dict[str, Any]:
    changed = deepcopy(ports)
    row, sources = changed["new_row"], changed["sources"]
    opening = row["snapshot"]["opening"]
    decision = opening["decision"]
    context = decision["inputs"]["context"]
    operation = next(
        item
        for item in sources["activity_operations"]
        if item["operation_type"] == "task_publication_preview"
    )
    captured = next(
        item
        for item in sources["activity_operations"]
        if item["operation_type"] == "task_agent_plan_read"
    )
    evidence = next(
        item for item in sources["evidence"] if str(item["id"]) == str(row["decision_evidence_id"])
    )
    if fault in {"tenant_id", "task_id", "release_id", "created_by", "capability_id"}:
        row[fault] = str(uuid4())
    elif fault == "nested_parent":
        row["parent_skill_run_id"] = str(uuid4())
    elif fault == "nested_slot":
        row["tool_slot"] = "invented.binding.v1"
    elif fault == "native_request_hash":
        row["native_request_hash"] = "f" * 64
    elif fault == "self_declared_permit":
        row["snapshot"]["permit"] = {"permission_granted": True}
    elif fault == "actor":
        context["actor_principal_id"] = str(uuid4())
    elif fault == "scope":
        context["scope"]["workspace_id"] = str(uuid4())
    elif fault == "organization_scope":
        context["scope"]["organization_id"] = str(uuid4())
    elif fault == "release_checksum":
        context["release"]["checksum"] = "f" * 64
    elif fault == "tool_checksum":
        row["snapshot"]["requirement"]["capability"]["checksum"] = "f" * 64
    elif fault == "tool_version":
        row["capability_version"] += 1
    elif fault == "input_digest":
        sources["tasks"][0]["input_digest"] = "f" * 64
    elif fault == "source_manifest":
        sources["tasks"][0]["input_manifest"]["sources"] = []
    elif fault == "release_tool_node":
        nodes = sources["employee_releases"][0]["snapshot"]["dependency_manifest"]["nodes"]
        nodes[:] = [
            node
            for node in nodes
            if str(node["descriptor"]["reference"]["object_id"]) != str(row["capability_id"])
        ]
    elif fault == "missing_environment":
        sources["connector_environment_bindings"] = []
    elif fault == "missing_connector":
        sources["connector_versions"] = []
    elif fault == "current_native_run":
        sources["workflow_execution_chains"][0]["current_run_id"] = "another-native-run"
    elif fault == "closed_native_run":
        sources["workflow_execution_runs"][0]["close_status"] = "completed"
    elif fault == "native_generation":
        sources["workflow_execution_runs"][0]["run_generation"] += 1
    elif fault == "operation_type":
        operation["operation_type"] = "tool_call"
    elif fault == "operation_target":
        operation["target_id"] = str(uuid4())
    elif fault == "operation_hash":
        operation["request_hash"] = "f" * 64
    elif fault == "operation_native_run":
        operation["first_run_id"] = "another-native-run"
    elif fault == "operation_attempt":
        operation["attempt_count"] = 1
    elif fault == "operation_state":
        operation["state"] = "outcome_unknown"
    elif fault == "operation_receipt":
        operation["external_receipt"] = {"unverified": True}
    elif fault == "decision_evidence":
        evidence["verification_status"] = "unverified"
    elif fault == "decision_result":
        evidence["verification_details"]["result"] = "invalid"
    elif fault == "model_received":
        sources["model_calls"][0]["state"] = "sending"
    elif fault == "model_hash":
        sources["model_calls"][0]["request_hash"] = "f" * 64
    elif fault == "missing_model_receipt":
        sources["model_call_receipts"] = []
    elif fault == "missing_captured_plan":
        sources["activity_operations"].remove(captured)
    elif fault == "captured_request":
        captured["external_receipt"]["request"]["inputs"]["context"]["logical_step"] = "other"
    elif fault == "captured_disposition":
        captured["external_receipt"]["result"]["disposition"] = "execute"
    elif fault == "captured_approval":
        captured["external_receipt"]["result"]["requires_approval"] = False
    elif fault == "captured_requirement":
        captured["external_receipt"]["result"]["preview_requirements"] = []
    elif fault == "captured_native_activity":
        captured["external_receipt"]["activity_id"] = "another-native-activity"
    else:
        raise AssertionError(fault)
    if fault in {
        "captured_request",
        "captured_disposition",
        "captured_approval",
        "captured_requirement",
        "captured_native_activity",
    }:
        # A self-consistent digest cannot turn another plan/Activity into the
        # original checked plan. Exercise those joins beyond the hash checks.
        document = captured["external_receipt"]
        captured["request_hash"] = payload_checksum(document["request"])
        captured["result_digest"] = payload_checksum(document)
        if fault in {"captured_disposition", "captured_approval", "captured_requirement"}:
            opening["plan_checksum"] = payload_checksum(document["result"])
    if row["snapshot"] != ports["new_row"]["snapshot"]:
        row["request_hash"] = payload_checksum(row["snapshot"])
        operation["request_hash"] = row["request_hash"]
    return changed


async def test_0087_actual_preview_trigger_rejects_damaged_source_graph_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The full installed trigger rejects each changed source; no caller permit is accepted."""
    ports = await _preview_rows(monkeypatch)
    faults = (
        "tenant_id",
        "task_id",
        "release_id",
        "created_by",
        "capability_id",
        "nested_parent",
        "nested_slot",
        "native_request_hash",
        "self_declared_permit",
        "actor",
        "scope",
        "organization_scope",
        "release_checksum",
        "tool_checksum",
        "tool_version",
        "input_digest",
        "source_manifest",
        "release_tool_node",
        "missing_environment",
        "missing_connector",
        "current_native_run",
        "closed_native_run",
        "native_generation",
        "operation_type",
        "operation_target",
        "operation_hash",
        "operation_native_run",
        "operation_attempt",
        "operation_state",
        "operation_receipt",
        "decision_evidence",
        "decision_result",
        "model_received",
        "model_hash",
        "missing_model_receipt",
        "missing_captured_plan",
        "captured_request",
        "captured_disposition",
        "captured_approval",
        "captured_requirement",
        "captured_native_activity",
    )
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await _temporary_trigger_ports(connection)
            for fault in faults:
                with pytest.raises(DBAPIError) as rejected:
                    async with connection.begin_nested():
                        await _insert_preview_port(connection, _damaged_preview(ports, fault))
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514", fault
                assert await connection.scalar(text("SELECT count(*) FROM pg_temp.tool_calls")) == 0
            await connection.rollback()
    finally:
        await engine.dispose()


def _rebind_environment_ports(changed: dict[str, Any]) -> dict[str, Any]:
    """Rebind explicit SQL scope ports, without constructing a new public Release."""
    row, sources = changed["new_row"], changed["sources"]
    opening = row["snapshot"]["opening"]
    decision = opening["decision"]
    binding = sources["connector_environment_bindings"][0]
    target = binding["snapshot"]["definition"]["target"]
    binding["snapshot"]["definition"]["target_checksum"] = payload_checksum(target)
    binding["checksum"] = payload_checksum(binding["snapshot"])
    release = sources["employee_releases"][0]
    references = [
        *release["snapshot"]["content"]["environments"],
        *[
            node["descriptor"]["reference"]
            for node in release["snapshot"]["dependency_manifest"]["nodes"]
            if node["descriptor"]["reference"]["kind"] == "connector_environment"
        ],
    ]
    for reference in references:
        reference["checksum"] = binding["checksum"]
        reference["scope"] = deepcopy(binding["snapshot"]["scope"])
    release["checksum"] = payload_checksum(release["snapshot"])
    decision["inputs"]["context"]["release"]["checksum"] = release["checksum"]
    inputs = ModelCallInputs.model_validate(decision["inputs"])
    candidate = decision["cognition"]["decision"]
    candidate["identity"] = decision_identity(inputs).model_dump(mode="json")
    call = sources["model_calls"][0]
    call["call_key"], call["request_hash"] = model_call_key(inputs), model_request_hash(inputs)
    call["request_body"].update(
        **inputs.model_dump(mode="json"),
        call_key=call["call_key"],
        request_hash=call["request_hash"],
    )
    decision["cognition"]["invocation"]["request_hash"] = call["request_hash"]
    receipt = sources["model_call_receipts"][0]
    receipt["body"].update(request_hash=call["request_hash"], call_key=call["call_key"])
    receipt["checksum"] = payload_checksum(receipt["body"])
    evidence = next(
        value
        for value in sources["evidence"]
        if str(value["id"]) == str(row["decision_evidence_id"])
    )
    evidence["verification_details"]["identity"] = candidate["identity"]
    evidence["checksum"] = payload_checksum(evidence["verification_details"])
    candidate["evidence_checksum"] = evidence["checksum"]
    captured = next(
        value
        for value in sources["activity_operations"]
        if value["operation_type"] == "task_agent_plan_read"
    )
    document = captured["external_receipt"]
    document["request"] = deepcopy(decision)
    document["result"]["decision"] = deepcopy(candidate)
    captured["request_hash"] = payload_checksum(decision)
    captured["result_digest"] = payload_checksum(document)
    opening["plan_checksum"] = payload_checksum(document["result"])
    row["request_hash"] = payload_checksum(row["snapshot"])
    preview = next(
        value
        for value in sources["activity_operations"]
        if value["operation_type"] == "task_publication_preview"
    )
    preview["request_hash"] = row["request_hash"]
    return changed


def _other_target_scope(ports: dict[str, Any], field: str) -> dict[str, Any]:
    """Rebind hashes so target scope, rather than an old digest, rejects the port."""
    changed = deepcopy(ports)
    target = changed["sources"]["connector_environment_bindings"][0]["snapshot"]["definition"][
        "target"
    ]
    target["scope"][field] = str(uuid4())
    return _rebind_environment_ports(changed)


async def test_0087_workspace_environment_accepts_org_target_but_rejects_other_target_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SQL scope containment ports only; current release assembly cannot make this case."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    ports = await _preview_rows(monkeypatch, workspace_environment=True)
    environment = ports["sources"]["connector_environment_bindings"][0]["snapshot"]
    assert environment["scope"]["workspace_id"] == str(ports["sources"]["tasks"][0]["workspace_id"])
    assert environment["definition"]["target"]["scope"]["workspace_id"] is None
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await _temporary_trigger_ports(connection)
            savepoint = await connection.begin_nested()
            await _insert_preview_port(connection, ports)
            assert await connection.scalar(text("SELECT count(*) FROM pg_temp.tool_calls")) == 1
            await savepoint.rollback()
            for field in ("organization_id", "workspace_id"):
                with pytest.raises(DBAPIError) as rejected:
                    async with connection.begin_nested():
                        await _insert_preview_port(connection, _other_target_scope(ports, field))
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514", field
            await connection.rollback()
    finally:
        await engine.dispose()


async def _catalog(connection: AsyncConnection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in await connection.execute(
            text(
                "SELECT oid::bigint,proname,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid IN ('public.gridcrew_capability_registration_graph()'::regprocedure,"
                "'public.gridcrew_capability_operation_guard()'::regprocedure) ORDER BY proname"
            )
        )
    ]


async def test_0087_actual_ddl_roundtrip_preserves_oids_owner_acl_and_existing_triggers() -> None:
    """Real rolled-back migration DDL; neither public source rows nor history are inserted."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            installed = await _catalog(connection)
            assert len(installed) == 2
            trigger_query = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE tgfoid IN "
                "('public.gridcrew_capability_registration_graph()'::regprocedure,"
                "'public.gridcrew_capability_operation_guard()'::regprocedure) ORDER BY oid"
            )
            triggers = (await connection.execute(trigger_query)).all()
            assert len(triggers) == 3
            old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
            await connection.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
            for name in MIGRATION.FUNCTIONS:
                await connection.exec_driver_sql(
                    REPLACEMENT.replacement_sql(name, new[name], old[name])
                )
            reverted = await _catalog(connection)
            assert [row[:-1] for row in reverted] == [row[:-1] for row in installed]
            assert {row[1]: row[-1] for row in reverted} == old
            assert (await connection.execute(trigger_query)).all() == triggers
            for name in MIGRATION.FUNCTIONS:
                await connection.exec_driver_sql(
                    REPLACEMENT.replacement_sql(name, old[name], new[name])
                )
            assert await _catalog(connection) == installed
            assert (await connection.execute(trigger_query)).all() == triggers
            name = MIGRATION.FUNCTIONS[0]
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with connection.begin_nested():
                    await connection.exec_driver_sql(
                        REPLACEMENT.replacement_sql(name, old[name], new[name])
                    )
            assert await _catalog(connection) == installed
            await connection.rollback()
    finally:
        await engine.dispose()


async def test_0087_original_tool_skill_and_nested_graph_body_is_preserved_byte_for_byte() -> None:
    """Installed complete legacy branches remain the reviewed 0039/0066 body."""
    previous = import_module("migrations.versions.0066_m3_nested_tool_scope")
    old = MIGRATION.original_bodies()[MIGRATION.FUNCTIONS[0]]
    assert old == previous.updated_bodies()[previous.FUNCTION]
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            installed = await connection.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE "
                    "oid='public.gridcrew_capability_registration_graph()'::regprocedure"
                )
            )
            # The migration adds an early preview branch. Every original
            # declaration and legacy branch must occur in its original order.
            assert isinstance(installed, str)
            old_begin, old_tail = old.split("BEGIN", 1)
            assert installed.startswith(old_begin + "BEGIN")
            assert installed.endswith(old_tail)
    finally:
        await engine.dispose()


async def test_0087_preview_operation_identity_is_immutable_but_dispatch_facts_can_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Actual installed operation trigger over a typed temp operation, without public FKs."""
    ports = await _preview_rows(monkeypatch)
    operation = next(
        row
        for row in ports["sources"]["activity_operations"]
        if row["operation_type"] == "task_publication_preview"
    )
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql(
                "CREATE TEMP TABLE activity_operations ON COMMIT DROP AS "
                "SELECT * FROM public.activity_operations WITH NO DATA"
            )
            await connection.exec_driver_sql(
                "CREATE TRIGGER preview_operation_port BEFORE UPDATE OR DELETE "
                "ON pg_temp.activity_operations FOR EACH ROW "
                "EXECUTE FUNCTION public.gridcrew_capability_operation_guard()"
            )
            await connection.execute(
                text(
                    "INSERT INTO pg_temp.activity_operations SELECT * FROM "
                    "jsonb_populate_record(NULL::public.activity_operations,CAST(:row AS jsonb))"
                ),
                {"row": json.dumps(operation, default=str)},
            )
            for field, replacement in (
                ("tenant_id", uuid4()),
                ("operation_id", uuid4()),
                ("task_id", uuid4()),
                ("operation_type", "tool_call"),
                ("target_type", "skill"),
                ("target_id", uuid4()),
                ("request_hash", "f" * 64),
                ("first_run_id", "another-native-run"),
                ("created_at", datetime.now(UTC)),
            ):
                with pytest.raises(DBAPIError) as rejected:
                    async with connection.begin_nested():
                        await connection.execute(
                            text(
                                f"UPDATE pg_temp.activity_operations SET {field}=:value"  # noqa: S608 -- fixed field names
                            ),
                            {"value": replacement},
                        )
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514", field
            with pytest.raises(DBAPIError) as rejected:
                async with connection.begin_nested():
                    await connection.exec_driver_sql("DELETE FROM pg_temp.activity_operations")
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            await connection.exec_driver_sql(
                "UPDATE pg_temp.activity_operations SET attempt_count=1,state='outcome_unknown'"
            )
            assert (
                await connection.execute(
                    text("SELECT state,attempt_count FROM pg_temp.activity_operations")
                )
            ).one() == ("outcome_unknown", 1)
            other = deepcopy(operation)
            other["operation_id"], other["operation_type"] = uuid4(), "model_call"
            await connection.execute(
                text(
                    "INSERT INTO pg_temp.activity_operations SELECT * FROM "
                    "jsonb_populate_record(NULL::public.activity_operations,CAST(:row AS jsonb))"
                ),
                {"row": json.dumps(other, default=str)},
            )
            with pytest.raises(DBAPIError) as rejected:
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "UPDATE pg_temp.activity_operations "
                            "SET operation_type='task_publication_preview' WHERE operation_id=:id"
                        ),
                        {"id": other["operation_id"]},
                    )
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            await connection.rollback()
    finally:
        await engine.dispose()


async def test_0087_exact_downgrade_guard_rejects_either_preview_history_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Actual PL/pgSQL downgrade guard over typed history ports, not public history."""
    ports = await _preview_rows(monkeypatch)
    operation = next(
        row
        for row in ports["sources"]["activity_operations"]
        if row["operation_type"] == "task_publication_preview"
    )
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.exec_driver_sql("SET LOCAL search_path TO pg_temp, public")
            for name in ("tool_calls", "activity_operations"):
                await connection.exec_driver_sql(
                    f"CREATE TEMP TABLE {name} ON COMMIT DROP AS "  # noqa: S608 -- fixed table names
                    f"SELECT * FROM public.{name} WITH NO DATA"
                )
            guard = MIGRATION.DOWNGRADE_GUARD.replace(
                "public.tool_calls", "pg_temp.tool_calls"
            ).replace("public.activity_operations", "pg_temp.activity_operations")
            await connection.exec_driver_sql(guard)
            for name, row in (
                ("tool_calls", ports["new_row"]),
                ("activity_operations", operation),
            ):
                with pytest.raises(DBAPIError) as rejected:
                    async with connection.begin_nested():
                        await connection.execute(
                            text(
                                f"INSERT INTO pg_temp.{name} SELECT * FROM "  # noqa: S608 -- fixed table names
                                f"jsonb_populate_record(NULL::public.{name},CAST(:row AS jsonb))"
                            ),
                            {"row": json.dumps(row, default=str)},
                        )
                        await connection.exec_driver_sql(guard)
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514", name
            await connection.rollback()
    finally:
        await engine.dispose()
