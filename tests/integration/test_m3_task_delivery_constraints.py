"""Prepared real PostgreSQL counterexamples; not run while database verification is paused."""

import asyncio
import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from importlib import import_module
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.capability_identity import (
    capability_request_hash,
    nested_tool_request_hash,
)
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_contracts.task_delivery import TASK_DELIVERY_KIND, TASK_DELIVERY_SOURCE
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.agent_decision_evidence import (
    RecordedAgentDecision,
    SqlAgentDecisionEvidence,
)
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from gridcrew_persistence.models import EmployeeRelease, Task
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture
from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_fragment_context_suite_constraints import _use_0110_guard
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration

READABLE_MIGRATION = import_module("migrations.versions.0065_m3_readable_artifact_graph")
REPLACEMENT_HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
NESTED_SCOPE_MIGRATION = import_module("migrations.versions.0066_m3_nested_tool_scope")
RUNTIME_BINDING_MIGRATION = import_module("migrations.versions.0067_m3_runtime_input_bindings")
REVIEW_CLAIM_MIGRATION = import_module("migrations.versions.0112_m3_review_claim_sources")
READ_GRAPHS = (
    ("gridcrew_capability_result_graph", "SELECT 1 FROM artifacts a", "tool_call_results"),
    (
        "gridcrew_document_transport_graph",
        "SELECT 1 FROM artifacts a",
        "document_transport_observations",
    ),
    ("gridcrew_task_agent_delivery_graph", "SELECT 1 FROM task_input_artifacts i", "evidence"),
    ("gridcrew_task_agent_delivery_graph", "SELECT 1 FROM task_deliverables td", "evidence"),
)


async def _installed_runtime_source_function(connection: AsyncConnection) -> str:
    """Run entire installed new guard/source blocks over typed JSON ports, not a Run INSERT."""
    source = await connection.scalar(
        text(
            "SELECT prosrc FROM pg_proc "
            "WHERE oid='public.gridcrew_evaluation_run_graph()'::regprocedure"
        )
    )
    assert isinstance(source, str) and source == REVIEW_CLAIM_MIGRATION.updated_body()
    guard_start = source.index("    IF r.snapshot ? 'runtime_bindings'")
    guard_end = source.index(RUNTIME_BINDING_MIGRATION.OLD_CONFIG, guard_start)
    guard = source[guard_start:guard_end]
    assert guard == REVIEW_CLAIM_MIGRATION.PROFILE_GUARD
    block_start = source.index("        expected_refs:='[]'::jsonb;")
    block_end = source.index("        manifest:=", block_start)
    block = source[block_start:block_end]
    assert "SELECT f->'artifact' INTO pin" in block
    assert "IF c->'sources' IS DISTINCT FROM expected_refs THEN" in block
    assert REVIEW_CLAIM_MIGRATION.PIN_CHECK in block
    frozen_start = source.index("frozen jsonb:=")
    frozen_end = source.index(";\n    c jsonb;", frozen_start)
    frozen = source[frozen_start : frozen_end + 1]
    sql = (
        "CREATE FUNCTION pg_temp.m3_runtime_source_ports(run_data jsonb,dataset_data jsonb,"  # noqa: S608 -- exact installed guard/source blocks, never caller SQL
        "case_data jsonb) RETURNS jsonb LANGUAGE plpgsql AS $ports$\n"
        "DECLARE r public.evaluation_runs%ROWTYPE; dv public.dataset_versions%ROWTYPE;\n"
        + frozen
        + "\n c jsonb; wanted jsonb; pin jsonb; expected_refs jsonb;\nBEGIN\n"
        " SELECT * INTO r FROM jsonb_populate_record(NULL::public.evaluation_runs,run_data);\n"
        " SELECT * INTO dv FROM "
        "jsonb_populate_record(NULL::public.dataset_versions,dataset_data);\n"
        " c:=case_data;\n" + guard + block + " RETURN expected_refs;\nEND $ports$;"
    )
    await connection.exec_driver_sql(sql)
    return source


async def _runtime_source_ports(
    connection: AsyncConnection, run: dict[str, Any], dataset: dict[str, Any], case: dict[str, Any]
) -> list[dict[str, Any]]:
    raw = await connection.scalar(
        text(
            "SELECT pg_temp.m3_runtime_source_ports(CAST(:run AS jsonb),"
            "CAST(:dataset AS jsonb),CAST(:case AS jsonb))::text"
        ),
        {"run": json.dumps(run), "dataset": json.dumps(dataset), "case": json.dumps(case)},
    )
    assert isinstance(raw, str)
    result = json.loads(raw)
    assert isinstance(result, list)
    return cast(list[dict[str, Any]], result)


async def _runtime_source_rows(
    selected: bool,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore

    fixture = EvaluationRunFixture()
    request = fixture.request_run.model_copy(
        update={"runtime_bindings": runtime_binding_pin() if selected else None}
    )
    source = await fixture.authority.prepare(fixture.subject, request)
    snapshot = SqlEvaluationRunStore._snapshot(uuid4(), source)
    return (
        {"id": str(snapshot.run_id), "snapshot": snapshot.model_dump(mode="json")},
        {
            "dataset_id": str(source.dataset.dataset.id),
            "tenant_id": str(source.dataset.snapshot.tenant_id),
            "version": source.dataset.snapshot.version,
            "snapshot": source.dataset.snapshot.model_dump(mode="json"),
        },
        [case.model_dump(mode="json") for case in source.cases],
    )


@pytest.mark.parametrize("selected", [False, True])
async def test_0067_installed_complete_source_block_checks_all_60_typed_case_ports(
    selected: bool,
) -> None:
    """The complete installed source block agrees with Python for 60 old/new mappings.

    These public table row types are ports: no 180-Task assignment, FK, business
    authorization, model execution or whole Run trigger INSERT is claimed here.
    """
    run, dataset, cases = await _runtime_source_rows(selected)
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await _installed_runtime_source_function(connection)
            assert len(cases) == 60
            for case in cases:
                assert (
                    await _runtime_source_ports(connection, run, dataset, case) == case["sources"]
                )
                if case["case_id"].endswith("-S09"):
                    assert len(case["sources"]) == int(selected)
                    changed = deepcopy(case)
                    changed["sources"] = [] if selected else [case["goal_input"]]
                    with pytest.raises(DBAPIError) as rejected:
                        async with connection.begin_nested():
                            await _runtime_source_ports(connection, run, dataset, changed)
                    assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
    finally:
        await engine.dispose()


async def test_0067_installed_profile_and_source_blocks_reject_typed_json_port_tampering() -> None:
    """Real PL/pgSQL guard, fixture SELECT and final exact pin comparison, not a Run INSERT."""
    baseline_run, baseline_dataset, cases = await _runtime_source_rows(True)
    baseline_case = next(case for case in cases if case["case_id"] == "file_verify-S09")
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            await _installed_runtime_source_function(connection)
            for fault in (
                "unknown_profile",
                "profile_sha",
                "null_profile",
                "extra_profile_key",
                "missing_sha",
                "profile_array",
                "missing_fixture",
                "fixture_version",
                "fixture_sha",
                "artifact_sha",
                "artifact_id",
                "artifact_version",
                "empty_sources",
                "other_case",
            ):
                run, dataset, case = deepcopy((baseline_run, baseline_dataset, baseline_case))
                profile = run["snapshot"]["runtime_bindings"]
                fixtures = dataset["snapshot"]["fixtures"]
                fixture = next(
                    f
                    for f in fixtures
                    if (f["fixture_key"], f["source_version"]) == ("file.records", 1)
                )
                if fault == "unknown_profile":
                    profile["profile_key"] += ".unknown"
                elif fault == "profile_sha":
                    profile["checksum"] = "a" * 64
                elif fault == "null_profile":
                    run["snapshot"]["runtime_bindings"] = None
                elif fault == "extra_profile_key":
                    profile["case_sources"] = {}
                elif fault == "missing_sha":
                    profile.pop("checksum")
                elif fault == "profile_array":
                    run["snapshot"]["runtime_bindings"] = [profile]
                elif fault == "missing_fixture":
                    fixtures.remove(fixture)
                elif fault == "fixture_version":
                    fixture["source_version"] = 2
                elif fault == "fixture_sha":
                    fixture["checksum"] = "a" * 64
                elif fault == "artifact_sha":
                    fixture["artifact"]["checksum"] = "a" * 64
                elif fault == "artifact_id":
                    case["sources"][0]["artifact_id"] = str(uuid4())
                elif fault == "artifact_version":
                    case["sources"][0]["artifact_version"] += 1
                elif fault == "empty_sources":
                    case["sources"] = []
                else:
                    case = deepcopy(next(c for c in cases if c["case_id"] == "file_verify-N02"))
                    case["sources"] = []
                with pytest.raises(DBAPIError) as rejected:
                    async with connection.begin_nested():
                        await _runtime_source_ports(connection, run, dataset, case)
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514", fault
    finally:
        await engine.dispose()


async def test_0067_actual_ddl_roundtrip_preserves_oid_acl_owner_and_original_run_trigger() -> None:
    """Real DDL and actual empty selected-history guard; no evaluation rows inserted."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            name = RUNTIME_BINDING_MIGRATION.FUNCTION
            catalog = text(
                "SELECT oid::bigint,proowner::bigint,prolang::bigint,prosecdef,proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid='public.gridcrew_evaluation_run_graph()'::regprocedure"
            )
            triggers = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger "
                "WHERE tgfoid='public.gridcrew_evaluation_run_graph()'::regprocedure "
                "ORDER BY oid"
            )
            installed = (await connection.execute(catalog)).one()
            await _use_0110_guard(connection, name)
            original = (await connection.execute(catalog)).one()
            assert installed[-1] == REVIEW_CLAIM_MIGRATION.updated_body()
            assert installed[:-1] == original[:-1]
            trigger_rows = (await connection.execute(triggers)).all()
            assert len(trigger_rows) == 1 and trigger_rows[0].tgname == "trg_evaluation_run_graph"
            old, new = (
                RUNTIME_BINDING_MIGRATION.original_body(),
                RUNTIME_BINDING_MIGRATION.updated_body(),
            )
            assert original[-1] == new
            await connection.exec_driver_sql(RUNTIME_BINDING_MIGRATION.DOWNGRADE_GUARD)
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, new, old))
            reverted = (await connection.execute(catalog)).one()
            assert reverted[:-1] == original[:-1] and reverted[-1] == old
            assert (await connection.execute(triggers)).all() == trigger_rows
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, old, new))
            assert (await connection.execute(catalog)).one() == original
            assert (await connection.execute(triggers)).all() == trigger_rows
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with connection.begin_nested():
                    await connection.exec_driver_sql(
                        REPLACEMENT_HELPER.replacement_sql(name, old, new)
                    )
            assert (await connection.execute(catalog)).one() == original
            await connection.rollback()
            assert (await connection.execute(catalog)).one() == installed
    finally:
        await engine.dispose()


async def test_0067_exact_history_guard_select_detects_present_field_in_explicit_values_ports() -> (
    None
):
    """Actual history predicate with VALUES JSON ports, not fabricated constrained Run rows."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            query = RUNTIME_BINDING_MIGRATION.DOWNGRADE_HISTORY_QUERY
            assert query.count("public.evaluation_runs") == 1
            query = query.replace(
                "public.evaluation_runs", "(VALUES (CAST(:snapshot AS jsonb))) AS history(snapshot)"
            )
            for snapshot, expected in (
                ({}, False),
                ({"unrelated": True}, False),
                ({"runtime_bindings": None}, True),
                ({"runtime_bindings": runtime_binding_pin().model_dump(mode="json")}, True),
                ({"runtime_bindings": {"unrecognized": True}}, True),
            ):
                assert (
                    await connection.scalar(
                        text("SELECT EXISTS (" + query + ")"), {"snapshot": json.dumps(snapshot)}
                    )
                    is expected
                )
    finally:
        await engine.dispose()


async def _usage_lock_task(
    engine: AsyncEngine,
) -> tuple[async_sessionmaker[AsyncSession], ModelCallRequest]:
    """Persist a legal Task, without model facts or an executable M3 delivery graph."""
    from tests.fixtures.m3_model_messages import MessageFixture

    ids, checksum = await _seed_task_source(engine)
    task_id = uuid4()
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        release_checksum = await session.scalar(
            select(EmployeeRelease.checksum).where(
                EmployeeRelease.tenant_id == ids["tenant"], EmployeeRelease.id == ids["release"]
            )
        )
        assert isinstance(release_checksum, str)
        session.add(
            Task(
                id=task_id,
                tenant_id=ids["tenant"],
                organization_id=ids["organization"],
                workspace_id=ids["workspace"],
                requester_principal_id=ids["owner"],
                owner_principal_id=ids["owner"],
                employee_release_id=ids["release"],
                business_key="delivery-lock-" + task_id.hex,
                goal="Unexecuted PostgreSQL session ownership fixture",
                risk_level="low",
                input_manifest={},
                input_digest=payload_checksum({}),
            )
        )
    semantic = MessageFixture().request.model_dump(
        mode="json", exclude={"call_key", "request_hash", "budget_reservation_id"}
    )
    scope = {
        "tenant_id": str(ids["tenant"]),
        "organization_id": str(ids["organization"]),
        "workspace_id": str(ids["workspace"]),
    }
    semantic["context"].update(
        scope=scope,
        owner_type="task",
        owner_id=str(task_id),
        actor_principal_id=str(ids["owner"]),
        input_digest=payload_checksum({}),
    )
    semantic["context"]["release"].update(
        scope={**scope, "workspace_id": None},
        object_id=str(ids["release"]),
        version=1,
        checksum=release_checksum,
    )
    semantic["policy"]["scope"] = {**scope, "workspace_id": None}
    semantic["input_references"] = [
        {"artifact_id": str(ids["artifact"]), "artifact_version": 1, "checksum": checksum}
    ]
    inputs = ModelCallInputs.model_validate_json(json.dumps(semantic), strict=True)
    request = ModelCallRequest(
        **inputs.model_dump(),
        call_key=model_call_key(inputs),
        request_hash=model_request_hash(inputs),
        budget_reservation_id=uuid4(),
    )
    return sessions, request


def _usage_locks() -> SqlModelTaskUsageLimits:
    # lock_receipt itself uses real SQL; the observation port is never reached here.
    return SqlModelTaskUsageLimits(cast(SqlModelTransportObservations, object()))


async def _other_session_lock_is_rejected(
    sessions: async_sessionmaker[AsyncSession], request: ModelCallRequest, caller_pid: int
) -> None:
    async with sessions() as other:
        other_pid = await other.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(other_pid, int) and other_pid != caller_pid
        await other.execute(text("SET LOCAL lock_timeout = '100ms'"))
        with pytest.raises(DBAPIError) as rejected:
            await _usage_locks().lock_receipt(other, request)
        assert getattr(rejected.value.orig, "sqlstate", None) == "55P03"
        await other.rollback()


@pytest.mark.parametrize("outer_lock", ["update", "key_share"])
async def test_real_task_usage_lock_blocks_other_sessions_and_reenters_caller(
    outer_lock: str,
) -> None:
    """Actual PostgreSQL locks, including the KEY SHARE mode held by a referencing FK."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        sessions, request = await _usage_lock_task(engine)
        c = request.context
        async with sessions() as caller:
            transaction = await caller.begin()
            caller_pid = await caller.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(caller_pid, int)
            query = select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            query = (
                query.with_for_update()
                if outer_lock == "update"
                else query.with_for_update(read=True, key_share=True)
            )
            assert await caller.scalar(query) is not None
            await _other_session_lock_is_rejected(sessions, request, caller_pid)
            await asyncio.wait_for(_usage_locks().lock_receipt(caller, request), timeout=2)
            assert caller.get_transaction() is transaction and bool(transaction.is_active)
            await caller.rollback()
            assert not transaction.is_active
        async with sessions() as released, released.begin():
            await released.execute(text("SET LOCAL lock_timeout = '100ms'"))
            await _usage_locks().lock_receipt(released, request)
    finally:
        await engine.dispose()


async def test_bound_decision_native_clone_reuses_real_pg_transaction_and_caller_controls_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Production clone/record entry and real usage lock; decision data is an explicit port.

    No model receipt, native execution or complete delivery graph is certified by this test.
    """
    from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture

    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        sessions, request = await _usage_lock_task(engine)
        fixture = AgentEvidenceFixture(monkeypatch)
        producer = fixture.producer
        original_factory, original_read_only = producer._sessions, producer._read_only
        reference = AgentDecisionEvidenceReference(
            evidence_id=uuid4(),
            evidence_checksum="a" * 64,
            call_id=uuid4(),
            receipt_id=uuid4(),
            identity=decision_identity(request),
            result="checked_candidate",
            reason_code="agent.decision.checked_candidate",
        )
        marker = RecordedAgentDecision(reference, None)
        observed: list[tuple[AsyncSession, int]] = []

        async def decision_data_port(
            self: SqlAgentDecisionEvidence,
            session: AsyncSession,
            actual: ModelCallRequest,
            call_id: UUID,
            receipt_id: UUID,
            *,
            expected: AgentDecisionEvidenceReference | None = None,
            historical: bool = False,
        ) -> RecordedAgentDecision:
            assert self._read_only and actual == request and expected == reference
            assert (call_id, receipt_id, historical) == (
                reference.call_id,
                reference.receipt_id,
                False,
            )
            await _usage_locks().lock_receipt(session, actual)
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(pid, int)
            observed.append((session, pid))
            return marker

        monkeypatch.setattr(SqlAgentDecisionEvidence, "_record_in_session", decision_data_port)
        async with sessions() as caller:
            with pytest.raises(InvalidMutation):
                producer.with_session(caller)
            transaction = await caller.begin()
            caller_pid = await caller.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(caller_pid, int)
            await _usage_locks().lock_receipt(caller, request)
            scoped = producer.with_session(caller)
            native = scoped.with_native(fixture.d)
            for reader in (scoped, native):
                with pytest.raises(InvalidMutation):
                    await reader.record(request, reference.call_id, reference.receipt_id)
                wrong = reference.model_copy(
                    update={
                        "identity": reference.identity.model_copy(
                            update={"input_revision": request.context.input_revision + 1}
                        )
                    }
                )
                with pytest.raises(InvalidMutation):
                    await reader.record(
                        request, reference.call_id, reference.receipt_id, expected=wrong
                    )
                assert (
                    await asyncio.wait_for(
                        reader.record(
                            request, reference.call_id, reference.receipt_id, expected=reference
                        ),
                        timeout=2,
                    )
                    is marker
                )
                assert caller.get_transaction() is transaction and bool(transaction.is_active)
            assert observed == [(caller, caller_pid), (caller, caller_pid)]
            assert (
                producer._sessions is original_factory and producer._read_only == original_read_only
            )
            await _other_session_lock_is_rejected(sessions, request, caller_pid)
            await caller.rollback()
            assert not transaction.is_active
            # Closing/replacing the root transaction cannot revive an old request-scoped reader.
            await caller.begin()
            for reader in (scoped, native):
                with pytest.raises(InvalidMutation):
                    await reader.record(
                        request, reference.call_id, reference.receipt_id, expected=reference
                    )
            assert len(observed) == 2
            await caller.rollback()
        async with sessions() as released, released.begin():
            await released.execute(text("SET LOCAL lock_timeout = '100ms'"))
            await _usage_locks().lock_receipt(released, request)
    finally:
        await engine.dispose()


def _read_graph_rows() -> dict[str, Any]:
    """Typed relational ports for one installed predicate, not a persisted Task graph."""
    tenant, organization, workspace, artifact, actor, evidence, link, result, task = (
        str(uuid4()) for _ in range(9)
    )
    now = "2026-10-25T00:00:00Z"
    reference = {"artifact_id": artifact, "artifact_version": 1, "checksum": "a" * 64}
    body = {
        "implementation_digest": "c" * 64,
        "source": reference,
        "output": reference,
        "source_bytes": 37,
        "output_bytes": 37,
        "raw_size_bytes": 37,
    }
    return {
        "artifacts": [
            {"tenant_id": tenant, "id": artifact, "workspace_id": workspace, "status": "active"}
        ],
        "workspaces": [{"tenant_id": tenant, "id": workspace, "organization_id": organization}],
        "artifact_versions": [
            {
                "tenant_id": tenant,
                "artifact_id": artifact,
                "version": 1,
                "checksum": "a" * 64,
                "scan_status": "not_scanned",
                "storage_status": "available",
                "media_type": "application/json",
                "size_bytes": 37,
                "created_by": actor,
            }
        ],
        "artifact_evidence_links": [
            {
                "tenant_id": tenant,
                "id": link,
                "artifact_id": artifact,
                "artifact_version": 1,
                "evidence_id": evidence,
                "status": "active",
                "relation_type": "supports",
                "created_by": actor,
                "created_at": now,
            }
        ],
        "evidence": [
            {
                "tenant_id": tenant,
                "id": evidence,
                "organization_id": organization,
                "workspace_id": workspace,
                "source_kind": "capability_execution_result_v1",
                "source": "gridcrew.tool-gateway.capability-result.v1",
                "request_id": result,
                "service_or_model_version": "c" * 64,
                "verification_status": "verified",
                "schema_version": 1,
                "checksum": "b" * 64,
                "verification_details": body,
                "actor_id": actor,
                "data_time": now,
            }
        ],
        "task_input_artifacts": [
            {
                "tenant_id": tenant,
                "task_id": task,
                "input_role": "primary",
                "artifact_id": artifact,
                "artifact_version": 1,
            }
        ],
        "task_deliverables": [
            {
                "tenant_id": tenant,
                "task_id": task,
                "relation_type": "agent_result",
                "artifact_id": artifact,
                "artifact_version": 1,
                "created_at": now,
            }
        ],
        "new_row": {
            "id": result,
            "tenant_id": tenant,
            "output_artifact_id": artifact,
            "output_artifact_version": 1,
            "output_checksum": "a" * 64,
            "raw_artifact_id": artifact,
            "raw_artifact_version": 1,
            "raw_checksum": "a" * 64,
            "link_id": link,
            "raw_link_id": link,
            "evidence_id": evidence,
            "checksum": "b" * 64,
            "created_by": actor,
            "created_at": now,
            "actor_id": actor,
            "data_time": now,
        },
        "root": {"organization_id": organization, "workspace_id": workspace},
        "task": {"id": task, "organization_id": organization, "workspace_id": workspace},
        "body": body,
    }


async def _actual_read_predicate(connection: AsyncConnection, graph: int) -> str:
    name, marker, _ = READ_GRAPHS[graph]
    source = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:name AS regprocedure)"),
        {"name": "public." + name + "()"},
    )
    assert isinstance(source, str) and source.count(marker) == 1
    expression = marker + source.split(marker, 1)[1].split("\n       )", 1)[0]
    assert expression.count(READABLE_MIGRATION.NEW_SCAN) == 1
    return expression


async def _evaluate_read_predicate(
    connection: AsyncConnection, expression: str, graph: int, rows: dict[str, Any]
) -> bool:
    relations = (
        "artifacts",
        "workspaces",
        "artifact_versions",
        "artifact_evidence_links",
        "evidence",
        "task_input_artifacts",
        "task_deliverables",
    )
    ports = [
        f"{name} AS (SELECT * FROM "  # noqa: S608 -- fixed catalog type names
        f"jsonb_populate_recordset(NULL::public.{name},CAST(:{name} AS jsonb)))"
        for name in relations
    ]
    sql = (
        "WITH "  # noqa: S608 -- installed predicate and fixed catalog names in owned DB
        + ",".join(ports)
        + " SELECT EXISTS ("
        # Bind the PL/pgSQL local to its port, not the result composite's body column.
        + re.sub(r"(?<![\w.])body\b", "b.body", expression)
        + ") FROM jsonb_populate_record(NULL::public."
        + READ_GRAPHS[graph][2]
        + ",CAST(:new_row AS jsonb)) AS NEW"
        + " CROSS JOIN jsonb_populate_record(NULL::public.tool_calls,CAST(:root AS jsonb)) root"
        + " CROSS JOIN jsonb_populate_record(NULL::public.tasks,CAST(:task AS jsonb)) task"
        + " CROSS JOIN (SELECT CAST(:body AS jsonb) AS body) b"
    )
    value = await connection.scalar(
        text(sql),
        {name: json.dumps(value) for name, value in rows.items()},
    )
    assert isinstance(value, bool)
    return value


@pytest.mark.parametrize("graph", range(4))
async def test_actual_m3_read_predicates_allow_explicit_states_and_preserve_other_guards(
    graph: int,
) -> None:
    """Execute installed SQL with typed CTE ports, not a whole Task/trigger insertion."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            expression = await _actual_read_predicate(connection, graph)
            baseline = _read_graph_rows()
            if graph == 3:
                baseline["new_row"]["id"] = baseline["evidence"][0]["id"]
            for scan in ("clean", "not_scanned", "blocked", "failed", "pending", "unknown", None):
                rows = deepcopy(baseline)
                rows["artifact_versions"][0]["scan_status"] = scan
                assert await _evaluate_read_predicate(connection, expression, graph, rows) == (
                    scan in {"clean", "not_scanned"}
                ), scan
            changes = [
                ("artifact_versions", "checksum", "d" * 64),
                ("artifact_versions", "version", 2),
                ("artifact_versions", "size_bytes", 0),
                ("artifact_versions", "storage_status", "pending"),
                ("artifact_versions", "storage_status", "failed"),
                ("artifacts", "status", "archived"),
                ("artifacts", "tenant_id", str(uuid4())),
            ]
            if graph != 2:
                changes.extend(
                    [
                        ("workspaces", "organization_id", str(uuid4())),
                        ("artifact_versions", "media_type", "application/octet-stream"),
                        ("artifact_evidence_links", "status", "revoked"),
                        ("artifact_evidence_links", "evidence_id", str(uuid4())),
                    ]
                )
            for relation, field, value in changes:
                rows = deepcopy(baseline)
                rows[relation][0][field] = value
                assert not await _evaluate_read_predicate(connection, expression, graph, rows), (
                    relation,
                    field,
                )
    finally:
        await engine.dispose()


async def _nested_scope_rows(monkeypatch: pytest.MonkeyPatch, version: int) -> dict[str, Any]:
    """Real typed production request/manifest shapes; all SQL rows remain explicit ports."""
    from tests.fixtures.m3_file_results import file_result_fixture

    fixture = await file_result_fixture(monkeypatch, nested=True, prepare_parent=False)
    assert isinstance(fixture.request, TaskAgentNestedToolRequest)
    body = fixture.request.model_dump(mode="json")
    release = deepcopy(fixture.f.f.f.release.snapshot)

    def set_version(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("kind") in {"skill", "tool"} and "scope" in value:
                value["version"] = version
                value["checksum"] = payload_checksum(
                    {"kind": value["kind"], "id": value["object_id"], "version": version}
                )
            for child in value.values():
                set_version(child)
        elif isinstance(value, list):
            for child in value:
                set_version(child)

    set_version(body)
    set_version(release)
    context = body["parent"]["decision"]["inputs"]["context"]
    context["release"]["checksum"] = payload_checksum(release)
    identity = body["parent"]["decision"]["cognition"]["decision"]["identity"]
    identity["release_checksum"] = context["release"]["checksum"]
    identity["context_checksum"] = payload_checksum(context)
    request = TaskAgentNestedToolRequest.model_validate_json(json.dumps(body), strict=True)
    c = request.parent.decision.inputs.context
    candidate = request.parent.decision.cognition.decision
    assert candidate is not None
    parent_id, operation_id = uuid4(), uuid4()
    parent_hash = capability_request_hash(request.parent)
    common = {
        "tenant_id": str(c.scope.tenant_id),
        "task_id": str(c.owner_id),
        "release_id": str(c.release.object_id),
        "organization_id": str(c.scope.organization_id),
        "workspace_id": str(c.scope.workspace_id),
        "created_by": str(c.actor_principal_id),
        "decision_evidence_id": str(candidate.evidence_id),
    }
    new_row = {
        **common,
        "id": str(uuid5(operation_id, "registration")),
        "parent_skill_run_id": str(parent_id),
        "tool_slot": "gridcrew.m3.artifact.inspect.tool.v1",
        "native_request_hash": parent_hash,
        "capability_id": str(request.tool.object_id),
        "capability_version": request.tool.version,
        "operation_id": str(operation_id),
        "request_hash": nested_tool_request_hash(request),
        "snapshot": request.model_dump(mode="json"),
    }
    return {
        "new_row": new_row,
        "skill_runs": [
            {
                **common,
                "id": str(parent_id),
                "request_hash": parent_hash,
                "snapshot": request.parent.model_dump(mode="json"),
            }
        ],
        "tool_versions": [
            {
                "tenant_id": str(c.scope.tenant_id),
                "object_id": str(request.tool.object_id),
                "version": request.tool.version,
                "checksum": request.tool.checksum,
            }
        ],
        "employee_releases": [
            {
                "tenant_id": str(c.scope.tenant_id),
                "id": str(c.release.object_id),
                "snapshot": release,
            }
        ],
        "activity_operations": [
            {
                "tenant_id": str(c.scope.tenant_id),
                "operation_id": str(operation_id),
                "task_id": str(c.owner_id),
                "operation_type": "tool_call",
                "target_type": "tool",
                "target_id": str(request.tool.object_id),
                "request_hash": new_row["request_hash"],
                "state": "claimed",
                "attempt_count": 0,
            }
        ],
    }


def _nested_if_predicate(source: str) -> str:
    start = "IF parent.id IS NULL"
    end = " THEN\n                RAISE EXCEPTION 'nested Tool"
    assert source.count(start) == source.count(end) == 1
    return "parent.id IS NULL" + source.split(start, 1)[1].split(end, 1)[0]


async def _nested_if_rejects(
    connection: AsyncConnection, predicate: str, rows: dict[str, Any]
) -> bool:
    """Entire installed nested IF plus its parent/version lookups, not a Tool INSERT."""
    relations = ("skill_runs", "tool_versions", "employee_releases", "activity_operations")
    ports = [
        f"{name} AS (SELECT * FROM "  # noqa: S608 -- fixed actual catalog type names
        f"jsonb_populate_recordset(NULL::public.{name},CAST(:{name} AS jsonb)))"
        for name in relations
    ]
    sql = (
        "WITH "  # noqa: S608 -- installed predicate and fixed typed relation ports in owned DB
        + ",".join(ports)
        + " SELECT ("
        + predicate
        + ") FROM jsonb_populate_record(NULL::public.tool_calls,CAST(:new_row AS jsonb)) AS NEW"
        + " LEFT JOIN skill_runs parent ON "
        + "(parent.tenant_id,parent.id)=(NEW.tenant_id,NEW.parent_skill_run_id)"
        + " LEFT JOIN LATERAL (SELECT checksum AS version_checksum FROM tool_versions WHERE "
        + "(tenant_id,object_id,version)="
        + "(NEW.tenant_id,NEW.capability_id,NEW.capability_version)) v"
        + " ON true"
    )
    result = await connection.scalar(
        text(sql), {key: json.dumps(value) for key, value in rows.items()}
    )
    assert isinstance(result, bool)
    return result


@pytest.mark.parametrize("version", [1, 2])
async def test_installed_nested_if_accepts_typed_versions_and_rejects_damaged_graph_ports(
    monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """Whole nested SQL condition over typed ports, not persisted FK/model/Task acceptance."""
    baseline = await _nested_scope_rows(monkeypatch, version)
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            source = await connection.scalar(
                text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:name AS regprocedure)"),
                {"name": "public." + NESTED_SCOPE_MIGRATION.FUNCTION + "()"},
            )
            assert isinstance(source, str) and source.count(NESTED_SCOPE_MIGRATION.NEW_TENANT) == 1
            predicate = _nested_if_predicate(source)
            assert not await _nested_if_rejects(connection, predicate, baseline)
            old = NESTED_SCOPE_MIGRATION.original_bodies()[NESTED_SCOPE_MIGRATION.FUNCTION]
            assert await _nested_if_rejects(connection, _nested_if_predicate(old), baseline)
            faults = (
                "tenant",
                "missing_scope",
                "kind",
                "organization",
                "checksum",
                "version",
                "missing_parent",
                "parent_snapshot",
                "native_hash",
                "missing_operation",
                "operation_hash",
                "operation_counter",
                "missing_skill_node",
                "dependency_reference",
                "binding",
                "missing_tool_node",
                "tool_descriptor",
            )
            for fault in faults:
                rows = deepcopy(baseline)
                new = rows["new_row"]
                tool = new["snapshot"]["tool"]
                nodes = rows["employee_releases"][0]["snapshot"]["dependency_manifest"]["nodes"]
                skill = next(n for n in nodes if n["descriptor"]["reference"]["kind"] == "skill")
                if fault == "tenant":
                    tool["scope"]["tenant_id"] = str(uuid4())
                elif fault == "missing_scope":
                    tool["tenant_id"] = new["tenant_id"]
                    tool.pop("scope")
                elif fault == "kind":
                    tool["kind"] = "skill"
                elif fault == "organization":
                    tool["scope"]["organization_id"] = str(uuid4())
                elif fault == "checksum":
                    tool["checksum"] = "f" * 64
                elif fault == "version":
                    new["capability_version"] = version + 1
                elif fault == "missing_parent":
                    rows["skill_runs"] = []
                elif fault == "parent_snapshot":
                    new["snapshot"]["parent"]["step"]["step_key"] = "changed_step"
                elif fault == "native_hash":
                    new["native_request_hash"] = "f" * 64
                elif fault == "missing_operation":
                    rows["activity_operations"] = []
                elif fault == "operation_hash":
                    rows["activity_operations"][0]["request_hash"] = "f" * 64
                elif fault == "operation_counter":
                    rows["activity_operations"][0]["attempt_count"] = 1
                elif fault == "missing_skill_node":
                    nodes.remove(skill)
                elif fault == "dependency_reference":
                    skill["dependencies"][0]["reference"]["object_id"] = str(uuid4())
                elif fault == "binding":
                    new["tool_slot"] = "changed.binding.v1"
                elif fault == "missing_tool_node":
                    nodes[:] = [n for n in nodes if n["descriptor"]["reference"]["kind"] != "tool"]
                elif fault == "tool_descriptor":
                    child = next(n for n in nodes if n["descriptor"]["reference"]["kind"] == "tool")
                    child["descriptor"]["implementation_digest"] = "f" * 64
                assert await _nested_if_rejects(connection, predicate, rows), fault
    finally:
        await engine.dispose()


async def test_0066_actual_function_ddl_roundtrip_preserves_oid_owner_acl_and_triggers() -> None:
    """Real historical DDL roundtrip inside head restoration; no business facts inserted."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            catalog = text(
                "SELECT oid::bigint,proowner::bigint,prolang::bigint,prosecdef,proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid='public.gridcrew_capability_registration_graph()'::regprocedure"
            )
            triggers = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger "
                "WHERE tgfoid='public.gridcrew_capability_registration_graph()'::regprocedure "
                "ORDER BY oid"
            )
            head = (await connection.execute(catalog)).one()
            trigger_rows = (await connection.execute(triggers)).all()
            assert len(trigger_rows) == 2
            name = NESTED_SCOPE_MIGRATION.FUNCTION
            old = NESTED_SCOPE_MIGRATION.original_bodies()[name]
            new = NESTED_SCOPE_MIGRATION.updated_bodies()[name]
            preview = import_module("migrations.versions.0087_m3_preview_registration_graph")
            current = preview.updated_bodies()[name]
            assert preview.original_bodies()[name] == new and head[-1] == current
            # 0087 extends this same function. Exercise 0066 against its exact
            # historical input inside the uncommitted catalog transaction,
            # then restore and compare the complete current head below.
            await connection.exec_driver_sql(preview.DOWNGRADE_GUARD)
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, current, new))
            original = (await connection.execute(catalog)).one()
            assert original[:-1] == head[:-1] and original[-1] == new
            await connection.exec_driver_sql(NESTED_SCOPE_MIGRATION.DOWNGRADE_GUARD)
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, new, old))
            reverted = (await connection.execute(catalog)).one()
            assert original[:-1] == reverted[:-1] and reverted[-1] == old
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, old, new))
            assert (await connection.execute(catalog)).one() == original
            assert (await connection.execute(triggers)).all() == trigger_rows
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with connection.begin_nested():
                    await connection.exec_driver_sql(
                        REPLACEMENT_HELPER.replacement_sql(name, old, new)
                    )
            assert (await connection.execute(catalog)).one() == original
            await connection.exec_driver_sql(REPLACEMENT_HELPER.replacement_sql(name, new, current))
            assert (await connection.execute(catalog)).one() == head
            assert (await connection.execute(triggers)).all() == trigger_rows
            await connection.rollback()
    finally:
        await engine.dispose()


async def test_0066_exact_downgrade_query_detects_typed_nested_history_ports() -> None:
    """Execute the exact guard SELECT with typed history ports, not persisted history."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            query = NESTED_SCOPE_MIGRATION.DOWNGRADE_GUARD.split("IF EXISTS (", 1)[1].split(
                ") THEN", 1
            )[0]
            sql = "WITH tool_calls AS (SELECT * FROM jsonb_populate_recordset("
            sql += "NULL::public.tool_calls,CAST(:history AS jsonb))) SELECT EXISTS ("
            sql += query.replace("public.tool_calls", "tool_calls") + ")"
            for parent in (None, str(uuid4())):
                assert await connection.scalar(
                    text(sql), {"history": json.dumps([{"parent_skill_run_id": parent}])}
                ) == (parent is not None)
    finally:
        await engine.dispose()


async def _read_function_catalog(connection: AsyncConnection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in await connection.execute(
            text(
                "SELECT oid::bigint,proname,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid IN ('public.gridcrew_capability_result_graph()'::regprocedure,"
                "'public.gridcrew_document_transport_graph()'::regprocedure,"
                "'public.gridcrew_task_agent_delivery_graph()'::regprocedure) ORDER BY proname"
            )
        )
    ]


async def test_0065_roundtrip_preserves_function_identity_permissions_and_trigger_graph() -> None:
    """Actual migration DDL in a rolled-back owned transaction; no M3 facts are inserted."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            original = await _read_function_catalog(connection)
            assert len(original) == 3
            triggers = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE tgfoid IN "
                "('public.gridcrew_capability_result_graph()'::regprocedure,"
                "'public.gridcrew_document_transport_graph()'::regprocedure,"
                "'public.gridcrew_task_agent_delivery_graph()'::regprocedure) ORDER BY oid"
            )
            before_triggers = (await connection.execute(triggers)).all()
            assert len(before_triggers) == 4
            old, new = READABLE_MIGRATION.original_bodies(), READABLE_MIGRATION.updated_bodies()
            current = import_module("migrations.versions.0075_m3_file_v2_result_graph")
            modern = import_module("migrations.versions.0088_m3_file_v3_result_graph")
            review = import_module("migrations.versions.0111_m3_delivery_review")
            latest = current.updated_bodies()[current.DELIVERY]
            installed = review.updated_body()
            assert review.original_body() == modern.updated_bodies()[modern.DELIVERY]
            assert modern.original_bodies()[modern.DELIVERY] == latest
            assert {row[1]: row[-1] for row in original} == {**new, modern.DELIVERY: installed}
            await connection.exec_driver_sql(
                REPLACEMENT_HELPER.replacement_sql(modern.DELIVERY, installed, latest)
            )
            v2_catalog = await _read_function_catalog(connection)
            assert [row[:-1] for row in v2_catalog] == [row[:-1] for row in original]
            assert current.original_bodies()[current.DELIVERY] == new[current.DELIVERY]
            assert {row[1]: row[-1] for row in v2_catalog} == {**new, current.DELIVERY: latest}
            await connection.exec_driver_sql(
                REPLACEMENT_HELPER.replacement_sql(current.DELIVERY, latest, new[current.DELIVERY])
            )
            historical = await _read_function_catalog(connection)
            assert [row[:-1] for row in historical] == [row[:-1] for row in original]
            await connection.exec_driver_sql(READABLE_MIGRATION.DOWNGRADE_GUARD)
            for name in old:
                await connection.exec_driver_sql(
                    REPLACEMENT_HELPER.replacement_sql(name, new[name], old[name])
                )
            reverted = await _read_function_catalog(connection)
            for before, after in zip(original, reverted, strict=True):
                assert before[:-1] == after[:-1]
                assert after[-1] == old[after[1]]
            for name in old:
                await connection.exec_driver_sql(
                    REPLACEMENT_HELPER.replacement_sql(name, old[name], new[name])
                )
            assert await _read_function_catalog(connection) == historical
            assert (await connection.execute(triggers)).all() == before_triggers
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with connection.begin_nested():
                    name = next(iter(old))
                    await connection.exec_driver_sql(
                        REPLACEMENT_HELPER.replacement_sql(name, old[name], new[name])
                    )
            assert await _read_function_catalog(connection) == historical
            await connection.exec_driver_sql(
                REPLACEMENT_HELPER.replacement_sql(current.DELIVERY, new[current.DELIVERY], latest)
            )
            assert await _read_function_catalog(connection) == v2_catalog
            assert (await connection.execute(triggers)).all() == before_triggers
            await connection.exec_driver_sql(
                REPLACEMENT_HELPER.replacement_sql(modern.DELIVERY, latest, installed)
            )
            assert await _read_function_catalog(connection) == original
            assert (await connection.execute(triggers)).all() == before_triggers
            await connection.rollback()
            assert await _read_function_catalog(connection) == original
    finally:
        await engine.dispose()


@pytest.mark.parametrize("history", ["skill", "tool", "raw", "delivery_source", "delivery_output"])
async def test_0065_downgrade_query_retains_each_unscanned_history_path(history: str) -> None:
    """Installed types and exact guard query, with CTE history ports rather than saved rows."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            fixture = _read_graph_rows()
            version = fixture["artifact_versions"][0]
            reference = fixture["body"]["source"]
            history_row = {
                "tenant_id": version["tenant_id"],
                "output_artifact_id": version["artifact_id"],
                "output_artifact_version": version["version"],
                "raw_artifact_id": version["artifact_id"],
                "raw_artifact_version": version["version"],
                "source_kind": "task_agent_delivery_v1",
                "verification_details": {
                    "source" if history == "delivery_source" else "output": reference
                },
            }
            relations = (
                "skill_run_results",
                "tool_call_results",
                "document_transport_observations",
                "evidence",
                "artifact_versions",
            )
            selected = {
                "skill": "skill_run_results",
                "tool": "tool_call_results",
                "raw": "document_transport_observations",
                "delivery_source": "evidence",
                "delivery_output": "evidence",
            }[history]
            rows: dict[str, list[dict[str, Any]]] = {name: [] for name in relations}
            rows[selected] = [history_row]
            rows["artifact_versions"] = [version]
            ports = [
                f"{name} AS (SELECT * FROM "  # noqa: S608 -- fixed catalog type names
                f"jsonb_populate_recordset(NULL::public.{name},CAST(:{name} AS jsonb)))"
                for name in relations
            ]
            sql = (
                "WITH "
                + ",".join(ports)
                + " SELECT EXISTS ("
                + READABLE_MIGRATION.DOWNGRADE_HISTORY_QUERY.replace("public.", "")
                + ")"
            )
            for scan in ("not_scanned", "clean", "blocked", None):
                version["scan_status"] = scan
                assert await connection.scalar(
                    text(sql),
                    {name: json.dumps(value) for name, value in rows.items()},
                ) == (scan == "not_scanned")
            version["scan_status"] = "not_scanned"
            version["version"] = 2
            assert not await connection.scalar(
                text(sql), {name: json.dumps(value) for name, value in rows.items()}
            )
    finally:
        await engine.dispose()


async def test_delivery_additive_indexes_and_deferred_guards_exist_on_real_postgres() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            indexes = set(
                await connection.scalars(
                    text(
                        "SELECT indexname FROM pg_indexes WHERE indexname IN "
                        "('uq_agent_delivery_task','uq_task_agent_delivery')"
                    )
                )
            )
            assert indexes == {"uq_agent_delivery_task", "uq_task_agent_delivery"}
            rows = (
                await connection.execute(
                    text(
                        "SELECT tgname,tgdeferrable,tginitdeferred FROM pg_trigger "
                        "WHERE tgname IN ('trg_task_agent_delivery_graph',"
                        "'trg_task_agent_delivery_member','trg_task_agent_delivery_operation')"
                    )
                )
            ).all()
            assert len(rows) == 3 and all(r.tgdeferrable and r.tginitdeferred for r in rows)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("convert", [False, True])
async def test_unrelated_or_ordinary_evidence_cannot_become_task_delivery(convert: bool) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    identity = uuid4()
    now = datetime.now(UTC)
    try:
        async with engine.begin() as connection:
            with pytest.raises(
                DBAPIError,
                match=("immutable" if convert else "must commit as their exact original graph"),
            ):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO evidence "
                            "(id,tenant_id,organization_id,workspace_id,source_kind,source,"
                            "data_time,checksum,verification_status,verification_details,schema_version,"
                            "actor_id,correlation_id,trace_id) VALUES "
                            "(:id,:tenant,:organization,:workspace,:kind,:source,:now,:sha,'verified',"
                            "CAST(:body AS jsonb),1,:owner,"
                            "'native-delivery-fixture','native-fixture')"
                        ),
                        {
                            **ids,
                            "id": identity,
                            "kind": "ordinary-fixture" if convert else TASK_DELIVERY_KIND,
                            "source": TASK_DELIVERY_SOURCE,
                            "now": now,
                            "sha": "a" * 64,
                            "body": json.dumps(
                                {"task_id": str(uuid4()), "operation_id": str(uuid4())}
                            ),
                        },
                    )
                    if convert:
                        await connection.execute(
                            text(
                                "UPDATE evidence SET source_kind=:kind "
                                "WHERE tenant_id=:tenant AND id=:id"
                            ),
                            {"kind": TASK_DELIVERY_KIND, "tenant": ids["tenant"], "id": identity},
                        )
                    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM evidence WHERE tenant_id=:tenant AND id=:id"),
                    {"tenant": ids["tenant"], "id": identity},
                )
                == 0
            )
    finally:
        await engine.dispose()
