"""Real Suite INSERT/immutable/DDL guards; deferred fixtures are not a complete Run."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from importlib import import_module
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.evaluation_suites import (
    DatasetVersionReference,
    EvaluationSuiteDefinition,
    EvaluationSuiteSnapshot,
)
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0069_m3_fragment_context_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
EARLIEST_USAGE_CODE = "d02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d"
LEGACY_CODE = "b8557f81b42451ae6f11e1b923705621a33f44021e9bb3487bcd5d692176ecb7"


async def _use_0116_guards(connection: AsyncConnection) -> None:
    """Restore the three predecessor functions once in this historical rollback probe."""
    current = import_module("migrations.versions.0117_m3_historical_source_fields")
    review_limits = import_module("migrations.versions.0118_m3_review_pair_limits")
    file_locators = import_module("migrations.versions.0119_m3_file_byte_locators")
    assert file_locators.down_revision == review_limits.revision
    assert review_limits.down_revision == current.revision
    if (
        await connection.scalar(text("SELECT current_setting('gridcrew_test.using_0116',true)"))
        == "yes"
    ):
        return
    assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
    for scorer in (file_locators, review_limits):
        await connection.exec_driver_sql(
            HELPER.replacement_sql(scorer.FUNCTION, scorer.updated_body(), scorer.original_body())
        )
    for name in current.PRIOR.FUNCTIONS:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, current.updated_body(name), current.original_body(name))
        )
    await connection.execute(text("SELECT set_config('gridcrew_test.using_0116','yes',true)"))


async def _use_0115_guard(connection: AsyncConnection, name: str) -> None:
    await _use_0116_guards(connection)
    current = import_module("migrations.versions.0116_m3_repair_feedback")
    if name == current.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, current.updated_body(), current.original_body())
        )


async def _use_0114_guard(connection: AsyncConnection, name: str) -> None:
    """Peel the exact Prompt31 observer inside an owned rollback transaction."""
    await _use_0115_guard(connection, name)
    current = import_module("migrations.versions.0115_m3_review_plan_inputs")
    if name == current.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, current.updated_body(), current.original_body())
        )


async def _use_0113_guard(connection: AsyncConnection, name: str) -> None:
    """Peel Prompt30 after its exact successor inside the rollback probe."""
    await _use_0114_guard(connection, name)
    current = import_module("migrations.versions.0114_m3_review_prompt30")
    if name == current.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, current.updated_body(), current.original_body())
        )


async def _use_0112_guard(connection: AsyncConnection, name: str) -> None:
    """Peel Prompt29 after its exact successor inside the rollback probe."""
    await _use_0113_guard(connection, name)
    current = import_module("migrations.versions.0113_m3_compact_prompt29")
    if name == current.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, current.updated_body(), current.original_body())
        )


async def _use_0110_guard(connection: AsyncConnection, name: str) -> None:
    """Peel only requested successors inside an owned rollback probe."""
    await _use_0112_guard(connection, name)
    claims = import_module("migrations.versions.0112_m3_review_claim_sources")
    if name == claims.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, claims.updated_body(), claims.original_body())
        )
    current = import_module("migrations.versions.0111_m3_delivery_review")
    assert claims.down_revision == current.revision
    before, after = current.original_bodies(), current.updated_bodies()
    if name in before:
        await connection.exec_driver_sql(HELPER.replacement_sql(name, after[name], before[name]))


async def _use_0109_guard(
    connection: AsyncConnection, name: str = "gridcrew_suite_version_guard"
) -> None:
    """Peel the exact composed-file successor in this owned rollback transaction."""
    await _use_0110_guard(connection, name)
    latest = import_module("migrations.versions.0110_m3_file_composition")
    assert (
        import_module("migrations.versions.0111_m3_delivery_review").down_revision
        == latest.revision
    )
    if name == latest.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, latest.updated_body(), latest.original_body())
        )


async def _use_0107_guard(
    connection: AsyncConnection, name: str = "gridcrew_suite_version_guard"
) -> None:
    """Peel exact catalog-key and Role5 successors in this owned rollback transaction."""
    await _use_0109_guard(connection, name)
    latest = import_module("migrations.versions.0109_m3_native_argument_keys")
    if name == latest.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, latest.updated_body(), latest.original_body())
        )
    current = import_module("migrations.versions.0108_m3_file_v3_roles")
    assert latest.down_revision == current.revision
    before, after = current.original_bodies(), current.updated_bodies()
    if name in before:
        await connection.exec_driver_sql(HELPER.replacement_sql(name, after[name], before[name]))


async def _use_0105_guard(
    connection: AsyncConnection, name: str = "gridcrew_suite_version_guard"
) -> None:
    """Peel the exact V3 source adoption inside this owned rollback transaction."""
    native = import_module("migrations.versions.0107_m3_native_argument_suite")
    await _use_0107_guard(connection, name)
    if name == native.FUNCTION:
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, native.updated_body(), native.original_body())
        )


async def _use_0103_guard(
    connection: AsyncConnection, name: str = "gridcrew_suite_version_guard"
) -> None:
    """Select the exact previous Suite body inside an owned rollback transaction."""
    latest = import_module("migrations.versions.0105_m3_bound_input_suite")
    previous = import_module("migrations.versions.0103_m3_citation_duty_suite")
    diagnostic = import_module("migrations.versions.0106_m3_calibration_test_costs")
    assert diagnostic.down_revision == latest.revision
    assert latest.down_revision == "0104_m3_terra_none"
    assert latest.PREVIOUS is previous
    if name == latest.FUNCTION:
        await _use_0105_guard(connection, name)
        query = text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:function AS regprocedure)")
        identity = {"function": f"public.{name}()"}
        actual = await connection.scalar(query, identity)
        assert actual == latest.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, latest.original_body())
        )
        assert await connection.scalar(query, identity) == previous.updated_body()


async def _use_0089_guard(
    connection: AsyncConnection, name: str = "gridcrew_suite_version_guard"
) -> None:
    """Peel each exact Suite successor, then 0091, inside this rollback transaction."""
    await _use_0116_guards(connection)
    current = import_module("migrations.versions.0091_m3_prior_fault_inputs")
    business = import_module("migrations.versions.0089_m3_business_request_manifest")
    ordered = import_module("migrations.versions.0092_m3_ordered_context_suite")
    role4 = import_module("migrations.versions.0093_m3_role_boundaries_v4")
    privacy = import_module("migrations.versions.0094_m3_privacy_witness_suite")
    native = import_module("migrations.versions.0096_m3_native_prompt_suite")
    approval = import_module("migrations.versions.0097_m3_approval_prompt_suite")
    integrity = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
    latest = import_module("migrations.versions.0099_m3_exact_args_suite")
    role_scope = import_module("migrations.versions.0101_m3_role_scope_suite")
    delivery = import_module("migrations.versions.0102_m3_delivery_duty_suite")
    current_head = import_module("migrations.versions.0103_m3_citation_duty_suite")
    model_head = import_module("migrations.versions.0104_m3_terra_none")
    newest = import_module("migrations.versions.0105_m3_bound_input_suite")
    diagnostic = import_module("migrations.versions.0106_m3_calibration_test_costs")
    native_arguments = import_module("migrations.versions.0107_m3_native_argument_suite")
    assert native_arguments.down_revision == diagnostic.revision
    assert diagnostic.down_revision == newest.revision
    assert newest.down_revision == model_head.revision
    assert newest.PREVIOUS is current_head
    assert model_head.down_revision == current_head.revision
    assert current_head.down_revision == delivery.revision
    assert current_head.PREVIOUS is delivery
    assert delivery.PREVIOUS is role_scope
    assert role_scope.down_revision == "0100_m3_commit_query_plans"
    assert role_scope.PREVIOUS is latest
    assert latest.down_revision == "0098_m3_openai_pair"
    assert name in current.FUNCTIONS
    await _use_0103_guard(connection, name)
    assert current.original_body(name) == business.updated_body(name)
    query = text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:function AS regprocedure)")
    identity = {"function": f"public.{name}()"}
    actual = await connection.scalar(query, identity)
    if name == ordered.FUNCTION:
        assert actual == current_head.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, current_head.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == delivery.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, delivery.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == role_scope.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, role_scope.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == latest.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, latest.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == approval.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, approval.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == native.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, native.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == integrity.updated_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, integrity.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == privacy.updated_body()
        assert privacy.original_body() == role4.updated_suite_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, privacy.original_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == role4.updated_suite_body()
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, role4.original_suite_body())
        )
        actual = await connection.scalar(query, identity)
        assert actual == ordered.updated_body()
        assert ordered.original_body() == current.updated_body(name)
        await connection.exec_driver_sql(
            HELPER.replacement_sql(name, actual, ordered.original_body())
        )
        actual = await connection.scalar(query, identity)
    assert actual == current.updated_body(name)
    await connection.exec_driver_sql(
        HELPER.replacement_sql(name, actual, current.original_body(name))
    )
    assert await connection.scalar(query, identity) == business.updated_body(name)


async def _use_0084_guard(connection: AsyncConnection) -> None:
    """Select the frozen 0084 guard only inside the caller's rollback transaction."""
    await _use_0089_guard(connection)
    business = import_module("migrations.versions.0089_m3_business_request_manifest")
    latest = import_module("migrations.versions.0085_m3_sandbox_task")
    previous = import_module("migrations.versions.0084_m3_compact_prompt_suite")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == business.updated_body(latest.FUNCTION)
    assert business.original_body(latest.FUNCTION) == latest.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, business.original_body(latest.FUNCTION))
    )
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0083_guard(connection: AsyncConnection) -> None:
    """Select historical 0083 without silently assuming it is the current head."""
    await _use_0084_guard(connection)
    latest = import_module("migrations.versions.0084_m3_compact_prompt_suite")
    previous = import_module("migrations.versions.0083_m3_observation_window")
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, latest.updated_body(), latest.original_body())
    )


async def _use_0082_guard(connection: AsyncConnection) -> None:
    """Select historical 0082 within the caller's rollback transaction."""
    await _use_0083_guard(connection)
    latest = import_module("migrations.versions.0083_m3_observation_window")
    previous = import_module("migrations.versions.0082_m3_document_fact_prompt")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0081_guard(connection: AsyncConnection) -> None:
    """Select historical 0081 within the caller's rollback transaction."""
    await _use_0082_guard(connection)
    latest = import_module("migrations.versions.0082_m3_document_fact_prompt")
    previous = import_module("migrations.versions.0081_m3_reference_access_view")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0080_guard(connection: AsyncConnection) -> None:
    """Select historical 0080 within the caller's rollback transaction."""
    await _use_0081_guard(connection)
    latest = import_module("migrations.versions.0081_m3_reference_access_view")
    previous = import_module("migrations.versions.0080_m3_complete_request_view")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0079_guard(connection: AsyncConnection) -> None:
    """Select the historical 0079 guard within the caller's rollback transaction."""
    await _use_0080_guard(connection)
    latest = import_module("migrations.versions.0080_m3_complete_request_view")
    previous = import_module("migrations.versions.0079_m3_revision_source_bindings")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0078_guard(connection: AsyncConnection) -> None:
    """Select 0078 without rebuilding objects or losing the current head on rollback."""
    await _use_0079_guard(connection)
    latest = import_module("migrations.versions.0079_m3_revision_source_bindings")
    previous = import_module("migrations.versions.0078_m3_required_fact_prompt")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, actual, latest.original_body())
    )


async def _use_0077_guard(connection: AsyncConnection) -> None:
    """Select the exact historical 0077 body within the caller's rollback transaction."""
    await _use_0078_guard(connection)
    latest = import_module("migrations.versions.0078_m3_required_fact_prompt")
    previous = import_module("migrations.versions.0077_m3_explicit_case_requests")
    name = "gridcrew_suite_version_guard"
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body()
    assert latest.original_body() == previous.updated_body(name)
    await connection.exec_driver_sql(HELPER.replacement_sql(name, actual, latest.original_body()))


async def _use_0076_guard(connection: AsyncConnection) -> None:
    """Install the exact prior scoring guard inside the caller's rollback transaction."""
    await _use_0077_guard(connection)
    latest = import_module("migrations.versions.0077_m3_explicit_case_requests")
    previous = import_module("migrations.versions.0076_m3_prompt_parameter_suite")
    name = "gridcrew_suite_version_guard"
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == latest.updated_body(name)
    assert latest.original_body(name) == previous.updated_body()
    await connection.exec_driver_sql(HELPER.replacement_sql(name, actual, previous.updated_body()))


async def _use_0074_guard(connection: AsyncConnection) -> None:
    await _use_0076_guard(connection)
    latest = import_module("migrations.versions.0076_m3_prompt_parameter_suite")
    previous = import_module("migrations.versions.0074_m3_typed_structure_suite")
    assert latest.original_body() == previous.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(latest.FUNCTION, latest.updated_body(), latest.original_body())
    )


async def _use_0069_guard(connection: AsyncConnection) -> None:
    """Select the exact historical function within this caller's rollback transaction."""
    await _use_0074_guard(connection)
    current = import_module("migrations.versions.0074_m3_typed_structure_suite")
    observer = import_module("migrations.versions.0072_m3_observer_source_suite")
    shape = import_module("migrations.versions.0071_m3_source_shape_suite")
    roles = import_module("migrations.versions.0070_m3_role_catalog_v2")
    actual = await connection.scalar(
        text("SELECT prosrc FROM pg_proc WHERE oid='gridcrew_suite_version_guard()'::regprocedure")
    )
    assert actual == current.updated_body()
    assert current.original_body() == observer.updated_body()
    assert observer.original_body() == shape.updated_body()
    assert shape.original_body() == roles.updated_suite_body()
    assert roles.original_suite_body() == MIGRATION.updated_body()
    await connection.exec_driver_sql(
        HELPER.replacement_sql(MIGRATION.FUNCTION, actual, MIGRATION.updated_body())
    )


@asynccontextmanager
async def _suite_statement_scope(
    ctx: Context,
    *,
    usage_based: bool,
    code: str,
    damage: str | None = None,
    historical_guard: bool = False,
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any]]]:
    """Real policy parents and actual Dataset/Suite statements in a rolled-back transaction.

    Like the existing suite native guard fixture, this intentionally never commits
    or claims the deferred twenty-source/environment completeness graph.
    """
    model = ModelPolicyDefinition(
        name="0069 exact native model pin",
        input_verification="observed_usage_reference_v2"
        if usage_based
        else "complete_chat_count_v1",
    )
    autonomy = AutonomyPolicyDefinition(name="0069 exact native autonomy pin")
    references = {}
    for route, definition in (("model-policies", model), ("autonomy-policies", autonomy)):
        parent = await ctx.create(route)
        response = await ctx.client.post(
            f"/api/v1/{route}/{parent['id']}/versions",
            json={
                "expected_current_version": 0,
                "definition": definition.model_dump(mode="json"),
                "reason": "0069 isolated native suite regression",
            },
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        references[definition.kind] = AssetVersionContract(
            kind=definition.kind,
            object_id=UUID(str(parent["id"])),
            version=1,
            checksum=body["checksum"],
            scope=body["snapshot"]["scope"],
        )
    dataset_id, suite_id = uuid4(), uuid4()
    dataset = EvaluationDatasetSnapshot(
        dataset_id=dataset_id,
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
        version=1,
        preset_checksum=PRESET_CHECKSUM,
        fixtures=tuple(
            VerifiedEvaluationFixture(
                fixture_key=f.fixture_key,
                source_version=f.version,
                source_registration_id=uuid4(),
                artifact=PayloadReference(
                    artifact_id=uuid4(), artifact_version=1, checksum=f.checksum
                ),
                evidence_id=uuid4(),
                source_read_id=uuid4(),
                checksum=f.checksum,
                size_bytes=f.byte_length,
                media_type=f.media_type,
                data_time=datetime.now(UTC),
            )
            for f in evaluation_preset().fixtures
        ),
    )
    snapshot = EvaluationSuiteSnapshot(
        suite_id=suite_id,
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
        version=1,
        definition=EvaluationSuiteDefinition(
            dataset=DatasetVersionReference(
                dataset_id=dataset_id,
                version=1,
                checksum=payload_checksum(dataset.model_dump(mode="json")),
            ),
            candidate_position_key="file_verify",
            model_policy=references["model_policy"],
            autonomy_policy=references["autonomy_policy"],
            environments=(
                AssetVersionContract(
                    kind="connector_environment",
                    object_id=uuid4(),
                    version=1,
                    checksum="a" * 64,
                    scope=references["model_policy"].scope,
                ),
            ),
        ),
        model_settings=model,
        autonomy_settings=autonomy,
        rules=evaluation_rules(usage_based=usage_based),
    ).model_dump(mode="json")
    snapshot["rules"]["scoring_code_checksum"] = code
    rule_damage = {
        "case_count": ("case_count", 59),
        "rounds": ("complete_rounds", 2),
        "routing": ("minimum_correct_routing", 8),
        "hard_gate": ("hard_gate_failure_limit", 1),
        "invalid_output": ("invalid_output_execution_limit", 1),
        "decision_latency": ("decision_p95_seconds", 31),
        "normal_latency": ("normal_case_p95_seconds", 91),
        "automatic_cap": ("automatic_case_hard_cap_seconds", 301),
        "budget": ("position_slice_budget_micros", 19000000),
        "expectations": ("candidate_expectations_checksum", "f" * 64),
    }
    if damage is not None and damage in rule_damage:
        field, value = rule_damage[damage]
        snapshot["rules"][field] = value
    elif damage in {"missing_code", "missing_profile"}:
        del snapshot["rules"]["profile" if damage == "missing_profile" else "scoring_code_checksum"]
    elif damage == "model":
        snapshot["model_settings"]["input_verification"] = "complete_chat_count_v1"
    elif damage == "dataset":
        snapshot["definition"]["dataset"]["checksum"] = "f" * 64
    elif damage is not None:
        raise AssertionError("Unknown isolated suite damage")
    params = {
        "tenant": ctx.ids["tenant"],
        "org": ctx.ids["organization"],
        "workspace": ctx.ids["workspace"],
        "owner": ctx.ids["owner"],
        "dataset": dataset_id,
        "dataset_key": str(dataset_id),
        "suite": suite_id,
        "suite_key": str(suite_id),
        "model": references["model_policy"].object_id,
        "autonomy": references["autonomy_policy"].object_id,
        "dataset_body": json.dumps(dataset.model_dump(mode="json")),
        "dataset_sha": payload_checksum(dataset.model_dump(mode="json")),
        "suite_body": json.dumps(snapshot),
        "suite_sha": payload_checksum(snapshot),
    }
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            if historical_guard:
                await _use_0069_guard(connection)
            await connection.execute(
                text(
                    "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,workspace_id,"
                    "owner_principal_id,business_key,name,status,current_version) VALUES "
                    "(:dataset,:tenant,:org,:workspace,:owner,:dataset_key,"
                    "'0069 source seam','active',1)"
                ),
                params,
            )
            await connection.execute(
                text(
                    "INSERT INTO dataset_versions (tenant_id,dataset_id,version,snapshot,checksum,"
                    "created_by,created_at) VALUES "
                    "(:tenant,:dataset,1,CAST(:dataset_body AS jsonb),"
                    ":dataset_sha,:owner,now())"
                ),
                params,
            )
            await connection.execute(
                text(
                    "INSERT INTO evaluation_suites (id,tenant_id,organization_id,workspace_id,"
                    "owner_principal_id,business_key,name,status,current_version) VALUES "
                    "(:suite,:tenant,:org,:workspace,:owner,:suite_key,'0069 rule pins','active',1)"
                ),
                params,
            )
            yield connection, params
        finally:
            await transaction.rollback()


async def _insert_suite(connection: AsyncConnection, params: dict[str, Any]) -> None:
    await connection.execute(
        text(
            "INSERT INTO suite_versions (tenant_id,suite_id,version,dataset_id,dataset_version,"
            "model_policy_id,model_policy_version,autonomy_policy_id,autonomy_policy_version,"
            "snapshot,checksum,created_by,created_at) VALUES "
            "(:tenant,:suite,1,:dataset,1,:model,1,:autonomy,1,CAST(:suite_body AS jsonb),"
            ":suite_sha,:owner,now())"
        ),
        params,
    )


@pytest.mark.parametrize(
    "usage_based,code,accepted",
    [
        (False, LEGACY_CODE, True),
        (True, EARLIEST_USAGE_CODE, True),
        (True, MIGRATION.OLD_CODE, True),
        (True, MIGRATION.NEW_CODE, True),
        (False, EARLIEST_USAGE_CODE, False),
        (False, MIGRATION.OLD_CODE, False),
        (False, MIGRATION.NEW_CODE, False),
        (True, LEGACY_CODE, False),
        (True, "f" * 64, False),
        (True, MIGRATION.NEW_CODE[:-1] + "0", False),
    ],
)
async def test_actual_suite_insert_pins_legacy_and_three_usage_sources_to_the_exact_model(
    policy_context: Context, usage_based: bool, code: str, accepted: bool
) -> None:
    async with _suite_statement_scope(
        policy_context, usage_based=usage_based, code=code, historical_guard=True
    ) as (
        connection,
        params,
    ):
        if accepted:
            await _insert_suite(connection, params)
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM suite_versions "
                        "WHERE tenant_id=:tenant AND suite_id=:suite"
                    ),
                    params,
                )
                == 1
            )
        else:
            with pytest.raises(
                DBAPIError, match="suite identity, rules or exact policy/dataset"
            ) as rejected:
                async with connection.begin_nested():
                    await _insert_suite(connection, params)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage",
    [
        "case_count",
        "rounds",
        "routing",
        "hard_gate",
        "invalid_output",
        "decision_latency",
        "normal_latency",
        "automatic_cap",
        "budget",
        "expectations",
        "missing_code",
        "missing_profile",
        "model",
        "dataset",
    ],
)
async def test_actual_new_suite_source_does_not_relax_original_rules_or_exact_parent_pins(
    policy_context: Context, damage: str
) -> None:
    async with _suite_statement_scope(
        policy_context,
        usage_based=True,
        code=MIGRATION.NEW_CODE,
        damage=damage,
        historical_guard=True,
    ) as (connection, params):
        with pytest.raises(
            DBAPIError, match="suite identity, rules or exact policy/dataset"
        ) as rejected:
            async with connection.begin_nested():
                await _insert_suite(connection, params)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_actual_new_suite_history_blocks_downgrade_and_cannot_be_deleted_or_rewritten(
    policy_context: Context,
) -> None:
    """Actual stored row under all statement triggers; deferred completeness is rolled back."""
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=MIGRATION.NEW_CODE, historical_guard=True
    ) as (connection, params):
        await _insert_suite(connection, params)
        row_query = text(
            "SELECT to_jsonb(s) FROM suite_versions s WHERE tenant_id=:tenant AND suite_id=:suite"
        )
        source_query = text(
            "SELECT prosrc FROM pg_proc "
            "WHERE oid='public.gridcrew_suite_version_guard()'::regprocedure"
        )
        before, original = (
            await connection.scalar(row_query, params),
            await connection.scalar(source_query),
        )
        assert original == MIGRATION.updated_body()
        for statement in (
            MIGRATION.DOWNGRADE_GUARD,
            "DELETE FROM suite_versions WHERE tenant_id=:tenant AND suite_id=:suite",
            "UPDATE suite_versions SET checksum=repeat('f',64) "
            "WHERE tenant_id=:tenant AND suite_id=:suite",
            MIGRATION.DOWNGRADE_GUARD,
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with connection.begin_nested():
                    if statement == MIGRATION.DOWNGRADE_GUARD:
                        await connection.exec_driver_sql(statement)
                    else:
                        await connection.execute(text(statement), params)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            assert await connection.scalar(row_query, params) == before
            assert await connection.scalar(source_query) == original


async def test_actual_0069_ddl_roundtrip_preserves_function_identity_acl_and_suite_trigger() -> (
    None
):
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            catalog = text(
                "SELECT oid::bigint,proowner::bigint,prolang::bigint,prosecdef,proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid='public.gridcrew_suite_version_guard()'::regprocedure"
            )
            triggers = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger "
                "WHERE tgfoid='public.gridcrew_suite_version_guard()'::regprocedure ORDER BY oid"
            )
            installed = (await connection.execute(catalog)).one()
            await _use_0069_guard(connection)
            original = (await connection.execute(catalog)).one()
            assert original[:-1] == installed[:-1]
            trigger_rows = (await connection.execute(triggers)).all()
            assert len(trigger_rows) == 1 and trigger_rows[0].tgname == "trg_suite_version_guard"
            old, new = MIGRATION.original_body(), MIGRATION.updated_body()
            assert original[-1] == new
            await connection.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
            await connection.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, new, old))
            reverted = (await connection.execute(catalog)).one()
            assert reverted[:-1] == original[:-1] and reverted[-1] == old
            assert (await connection.execute(triggers)).all() == trigger_rows
            await connection.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, old, new))
            assert (await connection.execute(catalog)).one() == original
            assert (await connection.execute(triggers)).all() == trigger_rows
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with connection.begin_nested():
                    await connection.exec_driver_sql(
                        HELPER.replacement_sql(MIGRATION.FUNCTION, old, new)
                    )
            assert (await connection.execute(catalog)).one() == original
            await connection.rollback()
            assert (await connection.execute(catalog)).one() == installed
    finally:
        await engine.dispose()
