"""0091 formal CaseInput SQL guards, using rollback-only real public metadata.

These tests do not upload S3 bytes, complete the deferred Dataset20-source graph,
execute a model/Task or establish runtime IAM. Only real public statement guards
are exercised; no trigger, FK or constraint is disabled or replaced by a mock.
"""

from __future__ import annotations

import hashlib
import json
from importlib import import_module
from typing import Any, Literal
from uuid import UUID

import pytest
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_prior_fault_inputs import requires_prior_fault
from gridcrew_application.evaluation_request_inputs import (
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_prior_fault_inputs import (
    EvaluationPriorFaultInput,
    PriorFaultModelFacts,
)
from gridcrew_contracts.prior_fault_records import PriorFaultRecordV1
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration.test_m3_explicit_case_request_constraints import (
    artifact_metadata,
    dataset_statement_scope,
    insert_version,
)
from tests.integration.test_m3_explicit_case_request_constraints import (
    insert_case as insert_formal_case,
)
from tests.integration.test_m3_prior_fault_records import (
    insert_case as insert_prior_case,
)
from tests.integration.test_m3_prior_fault_records import (
    insert_intent,
    insert_receipt,
    record_scope,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration
PRIOR_CASES = ("source_cite-S05", "file_verify-S05", "delivery_review-S05")


def migration_templates() -> str:
    # Import lazily: collection is offline and never opens a database connection.
    return str(import_module("migrations.versions.0091_m3_prior_fault_inputs").INPUT_TEMPLATES_JSON)


def metadata_from_record(body: dict[str, Any]) -> EvaluationPriorFaultInput:
    """Project actual stored record facts; this metadata grants no byte-read permission."""
    r = PriorFaultRecordV1.model_validate(body)
    o = r.observation
    return EvaluationPriorFaultInput(
        observation_id=o.id,
        record_checksum=payload_checksum(body),
        archive=r.archive,
        evidence_id=r.upload_evidence_id,
        facts=PriorFaultModelFacts.model_validate(
            {
                "source": "gateway_observed",
                "http_status": o.http_status,
                "attempts": o.attempts,
                "retries": o.retries,
                "operation_key": o.request.read.operation_key,
                "response_sha256": o.response_sha256,
                "response_bytes": o.response_bytes,
                "observed_at": o.completed_at,
            }
        ),
    )


async def dataset_snapshot(c: AsyncConnection, p: dict[str, Any]) -> EvaluationDatasetSnapshot:
    body = await c.scalar(
        text(
            "SELECT snapshot FROM public.dataset_versions WHERE "
            "(tenant_id,dataset_id,version)=(:tenant,:dataset,1)"
        ),
        p,
    )
    return EvaluationDatasetSnapshot.model_validate(body)


async def python_prior_goal(
    c: AsyncConnection, p: dict[str, Any], case_id: str
) -> ApprovedModelPayload:
    snapshot = await dataset_snapshot(c, p)
    case = next(case for case in evaluation_preset().cases if case.case_id == case_id)
    stored_record = (
        await c.execute(
            text(
                "SELECT snapshot FROM public.prior_fault_receipts "
                "WHERE (tenant_id,id)=(:tenant,:id)"
            ),
            p,
        )
    ).scalar_one()
    return case_input_for_dataset(
        snapshot,
        payload_checksum(snapshot.model_dump(mode="json")),
        case,
        prior_fault_metadata=metadata_from_record(stored_record),
    )


async def assert_actual_sql_prior_goal(
    c: AsyncConnection, p: dict[str, Any], case_id: str, payload: ApprovedModelPayload
) -> None:
    """PG rebuilds the dynamic branch from the original stored receipt, independently of Python."""
    snapshot = await dataset_snapshot(c, p)
    assert snapshot.request_manifest is not None
    templates = json.loads(migration_templates())
    templates[case_id]["request_manifest_checksum"] = request_manifest_checksum(
        snapshot.request_manifest
    )
    result = await c.execute(
        text(
            "WITH source AS (SELECT snapshot AS r,record_checksum FROM public.prior_fault_receipts "
            "WHERE (tenant_id,id)=(:tenant,:id)), goal AS (SELECT "
            "jsonb_set(CAST(:templates AS jsonb)->:case,'{prior_observations}',"
            "jsonb_build_array(jsonb_build_object("
            "'observation_id',r#>'{intent,id}','record_checksum',record_checksum,"
            "'archive',r->'archive','evidence_id',r->'upload_evidence_id',"
            "'facts',jsonb_build_object('source','gateway_observed','http_status',503,"
            "'attempts',1,'retries',0,'operation_key',r#>'{observation,request,read,operation_key}',"
            "'response_sha256',r#>'{observation,response_sha256}',"
            "'response_bytes',r#>'{observation,response_bytes}',"
            "'observed_at',r#>'{observation,completed_at}')))) AS body FROM source), "
            "canonical AS (SELECT public.gridcrew_m3_canonical_json(body) AS raw FROM goal) "
            "SELECT raw,encode(sha256(convert_to(raw,'UTF8')),'hex') AS sha,"
            "octet_length(convert_to(raw,'UTF8')) AS bytes FROM canonical"
        ),
        {**p, "case": case_id, "templates": json.dumps(templates)},
    )
    row = result.mappings().one()
    assert row["raw"].encode("utf-8") == payload.content
    assert row["sha"] == payload.checksum == hashlib.sha256(payload.content).hexdigest()
    assert row["bytes"] == len(payload.content)


async def goal_metadata(c: AsyncConnection, ctx: Context, raw: bytes) -> tuple[UUID, int, str]:
    return await artifact_metadata(
        c, ctx, {"checksum": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
    )


@pytest.mark.parametrize("case_id", PRIOR_CASES)
@pytest.mark.parametrize("request_version", [3, 4])
async def test_each_s05_dynamic_goal_reaches_formal_case_input_with_exact_pg_canonical_bytes(
    context: Context, case_id: str, request_version: Literal[3, 4]
) -> None:
    async with record_scope(context, case_id=case_id, request_version=request_version) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        payload = await python_prior_goal(c, p, case_id)
        await assert_actual_sql_prior_goal(c, p, case_id, payload)
        goal = await goal_metadata(c, context, payload.content)
        p["goal"] = goal
        await insert_prior_case(c, p)
        await insert_formal_case(c, p, goal, case_id=case_id)
        stored = (
            (
                await c.execute(
                    text(
                        "SELECT i.artifact_id,i.artifact_version,i.checksum,v.size_bytes "
                        "FROM public.evaluation_case_inputs i JOIN public.artifact_versions v ON "
                        "(v.tenant_id,v.artifact_id,v.version)="
                        "(i.tenant_id,i.artifact_id,i.artifact_version) "
                        "WHERE (i.tenant_id,i.dataset_id,i.dataset_version,i.case_id)="
                        "(:tenant,:dataset,1,:case)"
                    ),
                    {**p, "case": case_id},
                )
            )
            .mappings()
            .one()
        )
        assert (stored["artifact_id"], stored["artifact_version"], stored["checksum"]) == goal
        assert stored["size_bytes"] == len(payload.content)


@pytest.mark.parametrize("case_id", PRIOR_CASES)
async def test_s05_formal_input_requires_prior_case_binding_even_with_valid_receipt_and_goal(
    context: Context, case_id: str
) -> None:
    async with record_scope(context, case_id=case_id) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        payload = await python_prior_goal(c, p, case_id)
        goal = await goal_metadata(c, context, payload.content)
        p["goal"] = goal
        with pytest.raises(DBAPIError, match="exact original server fault association"):
            async with c.begin_nested():
                await insert_formal_case(c, p, goal, case_id=case_id)
        await insert_prior_case(c, p)
        await insert_formal_case(c, p, goal, case_id=case_id)


@pytest.mark.parametrize("case_id", PRIOR_CASES)
async def test_s05_formal_input_rejects_wrong_goal_checksum(context: Context, case_id: str) -> None:
    async with record_scope(context, case_id=case_id) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        payload = await python_prior_goal(c, p, case_id)
        goal = await goal_metadata(c, context, payload.content)
        p["goal"] = goal
        await insert_prior_case(c, p)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_formal_case(c, p, (goal[0], goal[1], "f" * 64), case_id=case_id)
        await insert_formal_case(c, p, goal, case_id=case_id)


@pytest.mark.parametrize(
    "field,value",
    [
        ("source", "user_report"),
        ("http_status", 200),
        ("attempts", 2),
        ("retries", 1),
        ("operation_key", "forged.operation"),
        ("response_sha256", "f" * 64),
        ("response_bytes", 1),
        ("observed_at", "2020-01-01T00:00:00Z"),
    ],
)
async def test_formal_s05_rejects_each_changed_finite_fault_fact(
    context: Context, field: str, value: object
) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        case_id = "file_verify-S05"
        payload = await python_prior_goal(c, p, case_id)
        # Mutate only the Goal, with matching actual Artifact metadata and a legal
        # prior binding. The 0091 canonical comparison must reject these labels.
        body = json.loads(payload.content)
        body["prior_observations"][0]["facts"][field] = value
        changed = assembly_bytes(body)
        goal = await goal_metadata(c, context, changed)
        assert goal[2] != payload.checksum
        p["goal"] = goal
        await insert_prior_case(c, p)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_formal_case(c, p, goal, case_id=case_id)
        assert (
            await c.scalar(
                text(
                    "SELECT count(*) FROM public.evaluation_case_inputs WHERE dataset_id=:dataset"
                ),
                p,
            )
            == 0
        )


@pytest.mark.parametrize("request_version", [3, 4])
async def test_all_57_nonprior_v3_static_goals_insert_without_prior_binding(
    context: Context,
    request_version: Literal[3, 4],
) -> None:
    async with dataset_statement_scope(context) as (c, p, body):
        body["request_manifest"] = synthetic_request_manifest(version=request_version).model_dump(
            mode="json"
        )
        await insert_version(c, p, body)
        snapshot = EvaluationDatasetSnapshot.model_validate(body)
        cases = tuple(
            case
            for case in evaluation_preset().cases
            if not requires_prior_fault(snapshot.request_manifest, case.case_id)
        )
        assert len(cases) == 57
        migration = import_module("migrations.versions.0117_m3_historical_source_fields")
        frozen = json.loads(
            migration.PRIOR.FROZEN_STATIC_JSON
            if request_version == 3
            else migration.corrected_static_goals()
        )
        for case in cases:
            payload = case_input_for_dataset(snapshot, payload_checksum(body), case)
            facts = {"checksum": payload.checksum, "size_bytes": len(payload.content)}
            assert facts == frozen[case.case_id]
            canonical = await c.scalar(
                text("SELECT public.gridcrew_m3_canonical_json(CAST(:body AS jsonb))"),
                {"body": payload.content.decode("utf-8")},
            )
            assert canonical.encode("utf-8") == payload.content
            goal = await artifact_metadata(c, context, facts)
            await insert_formal_case(c, p, goal, case_id=case.case_id)
        assert (
            await c.scalar(
                text(
                    "SELECT count(*) FROM public.evaluation_case_inputs WHERE dataset_id=:dataset"
                ),
                p,
            )
            == 57
        )
        assert (
            await c.scalar(
                text(
                    "SELECT count(*) FROM public.prior_fault_case_inputs WHERE dataset_id=:dataset"
                ),
                p,
            )
            == 0
        )
