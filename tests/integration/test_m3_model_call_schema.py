"""Real PG catalog guard inspection, not concurrency or supplier proof; pending Docker."""

import asyncio
import hashlib
import json
from functools import partial
from importlib import import_module
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from gridcrew_contracts.model_first_business import (
    EVALUATION_SOURCES,
    FILE_APPROVAL_WITHDRAWAL,
    FILE_WITHDRAWAL_RETEST,
    FORMAL_SOURCES,
    PRIMARY,
    SOURCE,
    STANDBY,
    target_basis_id,
)
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.model_first_business import first_business_dispatch_allowed
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import ReflectedForeignKeyConstraint
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    ROOT,
    migrate,
    owned_runtime_url,
    owned_url,
)

pytestmark = pytest.mark.integration


async def _local_rows(db: AsyncConnection, tables: dict[str, list[dict[str, Any]]]) -> None:
    for table, rows in tables.items():
        await db.execute(
            text(f"CREATE TEMP TABLE {table} ON COMMIT DROP AS TABLE public.{table} WITH NO DATA")
        )
        if rows:
            await db.execute(
                text(
                    f"INSERT INTO pg_temp.{table} SELECT * FROM "  # noqa: S608 -- fixed test schema
                    f"jsonb_populate_recordset(NULL::public.{table},CAST(:rows AS jsonb))"
                ),
                {"rows": json.dumps(rows)},
            )
    await db.execute(text("SET LOCAL search_path TO pg_temp,public"))


async def test_zero_send_replacement_requires_original_closure_and_identical_rules() -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    guard = import_module("migrations.versions.0123_m3_zero_send_replacement")
    tenant, org, workspace, actor, suite, op = (str(uuid4()) for _ in range(6))
    old = {
        "slot": "file_evaluation",
        "run_id": guard.OLD_RUN,
        "suite_id": suite,
        "suite_version": 2,
        "suite_checksum": "a" * 64,
        "executor_id": actor,
    }
    new = {
        **old,
        "slot": "file_evaluation_replacement",
        "run_id": guard.NEW_RUN,
        "suite_version": 3,
        "suite_checksum": "b" * 64,
    }

    def proof(identity: str, source: str, approval: dict[str, Any]) -> dict[str, Any]:
        return dict(
            id=identity,
            source=source,
            request_id=approval["run_id"],
            tenant_id=tenant,
            organization_id=org,
            workspace_id=workspace,
            actor_id=actor,
            schema_version=1,
            verification_status="verified",
            service_or_model_version="gpt-6.1-terra",
            source_kind="model_first_business_authorization_v1",
            verification_details={"approval": approval, "target": {"target_key": PRIMARY}},
        )

    original, replacement = (
        proof(guard.OLD_PRIMARY, guard.OLD_SOURCE, old),
        proof(guard.PRIMARY, guard.SOURCE, new),
    )
    member = {"tenant_id": tenant, "task_id": guard.OLD_TASK}
    versions = [
        dict(
            tenant_id=tenant,
            suite_id=suite,
            version=v,
            checksum=d * 64,
            snapshot={"version": v, "rules": {"observer_code": d, "limit_seconds": 90}},
        )
        for v, d in [(2, "a"), (3, "b")]
    ]
    tables = {
        "evidence": [original],
        "suite_versions": versions,
        "evaluation_case_tasks": [
            {**member, "run_id": guard.OLD_RUN, "round_number": 1, "case_id": "file_verify-N02"}
        ],
        "workflow_execution_runs": [
            {
                **member,
                "run_id": guard.OLD_NATIVE,
                "run_generation": 1,
                "close_status": "failed",
                "close_event_id": 31,
                "closed_at": "2026-11-17T09:57:44Z",
            }
        ],
        "activity_operations": [{**member, "operation_id": op}],
        "model_calls": [],
    }
    insert = text(
        "INSERT INTO pg_temp.evidence SELECT * FROM "
        "jsonb_populate_record(NULL::public.evidence,CAST(:doc AS jsonb))"
    )
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as db:
            await _local_rows(db, tables)
            await db.execute(
                text(
                    f"CREATE TRIGGER replacement BEFORE INSERT ON pg_temp.evidence "
                    f"FOR EACH ROW WHEN (NEW.id IN ('{guard.PRIMARY}','{guard.USE_ID}')) "
                    "EXECUTE FUNCTION gridcrew_m3_zero_send_replacement()"
                )
            )
            for perturbation, params in [
                ("UPDATE pg_temp.workflow_execution_runs SET close_event_id=NULL", {}),
                (
                    "UPDATE pg_temp.suite_versions SET "
                    "snapshot=jsonb_set(snapshot,'{rules,limit_seconds}','91') WHERE version=3",
                    {},
                ),
                (
                    "INSERT INTO pg_temp.model_calls (tenant_id,operation_id) VALUES (:t,:op)",
                    {"t": tenant, "op": op},
                ),
                ("INSERT INTO pg_temp.evidence (id) VALUES (:id)", {"id": guard.ACCESS_ID}),
            ]:
                async with db.begin_nested() as attempt:
                    await db.execute(text(perturbation), params)
                    with pytest.raises(DBAPIError, match="closed original N02"):
                        await db.execute(insert, {"doc": json.dumps(replacement)})
                    await attempt.rollback()
            await db.execute(insert, {"doc": json.dumps(replacement)})
            with pytest.raises(DBAPIError, match="superseded file evaluation"):
                async with db.begin_nested():
                    await db.execute(insert, {"doc": json.dumps({**original, "id": guard.USE_ID})})
            await db.execute(
                insert,
                {
                    "doc": json.dumps(
                        {
                            **replacement,
                            "id": guard.USE_ID,
                            "verification_details": {"approval_id": guard.PRIMARY},
                        }
                    )
                },
            )
    finally:
        await engine.dispose()


async def test_first_use_lock_works_with_append_only_runtime_evidence() -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    guard = import_module("migrations.versions.0123_m3_zero_send_replacement")
    runtime = create_async_engine(owned_runtime_url())
    try:
        async with runtime.begin() as db:
            assert await db.scalar(text("SELECT current_user")) == "gridcrew"
            assert not await db.scalar(text("SELECT has_table_privilege('evidence','UPDATE')"))
            assert await db.scalar(text("SELECT has_table_privilege('evidence','INSERT')"))
            with pytest.raises(
                DBAPIError, match="original file first-use authorization is missing"
            ):
                async with db.begin_nested():
                    await db.execute(
                        text(
                            "INSERT INTO evidence (id,source_kind) "
                            "VALUES (:id,'model_first_business_authorization_v1')"
                        ),
                        {"id": guard.PRIMARY},
                    )
    finally:
        await runtime.dispose()


def _withdrawal_receipt_rows(
    tables: dict[str, list[dict[str, Any]]], basis: dict[str, Any], use_id: str, task: str
) -> None:
    """A cancelled first case has an independently observed send and no reusable account row."""
    tenant = {"tenant_id": basis["tenant_id"]}
    approval, target = (basis["verification_details"][k] for k in ("approval", "target"))
    executor = approval["executor_id"]
    call, operation, reservation, observation, collector = (str(uuid4()) for _ in range(5))
    sent, request, captured, wire = (v * 64 for v in "abcd")
    basis["checksum"] = "e" * 64
    usage = {"input_tokens": 13, "output_tokens": 8}
    used = dict(
        call_id=call,
        task_id=task,
        approval_id=basis["id"],
        approval_checksum=basis["checksum"],
        request_hash=request,
        reservation_id=reservation,
        send_checksum=sent,
    )
    transport = dict(
        tenant_id=tenant["tenant_id"],
        call_id=call,
        attempt=1,
        send_checksum=sent,
        http_status=200,
        request_hash=request,
        body_bytes=120,
        receipt_checksum=wire,
        provider_request_id_checksum=hashlib.sha256(b"example-request").hexdigest(),
    )
    measured = dict(
        status="estimated",
        attempt=1,
        call_id=call,
        task_id=task,
        request_hash=request,
        send_checksum=sent,
        target=target,
        actual_model=target["model"],
        usage=usage,
        observation_evidence_id=observation,
        observation_checksum=captured,
        receipt_checksum=wire,
        quote_pin={
            "access_evidence_id": basis["id"],
            "access_evidence_checksum": basis["checksum"],
        },
    )
    for identifier, actor, kind, source, digest, details in (
        (use_id, executor, "model_first_business_send_v1", basis["source"], "f" * 64, used),
        (
            observation,
            collector,
            "model_transport_observation_v1",
            "gridcrew.model-gateway.transport.v1",
            captured,
            transport,
        ),
        (
            str(uuid4()),
            collector,
            "model_usage_estimate_v1",
            "gridcrew.model.usage-estimate.v1",
            "0" * 64,
            measured,
        ),
    ):
        tables["evidence"].append(
            {
                **basis,
                "id": identifier,
                "actor_id": actor,
                "source_kind": kind,
                "source": source,
                "request_id": call if identifier == use_id else identifier,
                "checksum": digest,
                "verification_details": details,
            }
        )
    tables["activity_operations"] = [dict(**tenant, task_id=task, operation_id=operation)]
    tables["model_calls"] = [
        dict(
            **tenant,
            id=call,
            operation_id=operation,
            request_hash=request,
            budget_reservation_id=reservation,
            deadline="2026-11-18T04:13:00Z",
            state="received",
            attempt_count=1,
            request_body={"max_input_tokens": 32, "max_output_tokens": 16},
        )
    ]
    tables["model_call_send_bindings"] = [
        dict(
            **tenant,
            call_id=call,
            attempt_number=1,
            checksum=sent,
            snapshot={"target": target, "native_window": {"task_id": task}},
        )
    ]
    tables["model_call_receipts"] = [
        dict(
            **tenant,
            id=str(uuid4()),
            call_id=call,
            attempt_number=1,
            body=dict(
                attempt=1,
                request_hash=request,
                evidence_ids=[observation],
                actual_model=target["model"],
                requested_target=PRIMARY,
                provider_key="openai_global_chat_v1",
                provider_request_id="example-request",
                received_at="2026-11-18T04:12:00Z",
                usage=usage,
                error={"reason_code": "model.semantic_validation_required"},
            ),
        )
    ]


@pytest.mark.parametrize(
    "stage",
    [
        "whole-run",
        "single-case",
        "judgment-pilot",
        "judgment-run",
        "scope-pilot",
        "scope-retest",
        "scope-run",
        "scope-segments",
        "scope-capture",
        "scope-withdrawal",
        "scope-withdrawal-retest",
        "scope-staged-qualification",
        "scope-release-qualification",
        "scope-release-replacement",
        "scope-release-sealing",
        "scope-release-acceptance",
        "scope-release-final",
        "scope-release-supplement-replacement",
        "scope-rollout-qualification",
    ],
)
async def test_scoring_opening_rechecks_the_predecessor_and_closed_cases(stage: str) -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    checkpoint = stage != "whole-run"
    guard = import_module(
        "migrations.versions."
        + ("0126_m3_case_first_use" if checkpoint else "0125_m3_scoring_first_use")
    )
    previous = guard.PREVIOUS
    prior_run = previous.RUN if checkpoint else previous.NEW_RUN
    prior_slot = "file_scoring" if checkpoint else "file_evaluation_replacement"
    slot = "file_case_checkpoint" if checkpoint else "file_scoring"
    function = (
        "gridcrew_m3_case_checkpoint_opening" if checkpoint else "gridcrew_m3_file_scoring_opening"
    )
    old_primary, old_source = previous.PRIMARY, previous.SOURCE
    access = previous.ACCESS if checkpoint else previous.ACCESS_ID
    source, run, primary = guard.SOURCE, guard.RUN, guard.PRIMARY
    trigger_arguments = ""
    withdrawn_predecessor = stage in {"scope-withdrawal-retest", "scope-staged-qualification"}
    if stage.startswith(("judgment-", "scope-")):
        module = {
            "scope-pilot": "0129_m3_scope_pair",
            "scope-retest": "0130_m3_scope_retest",
            "scope-run": "0130_m3_scope_retest",
            "scope-segments": "0131_m3_segmented_opening",
            "scope-capture": "0132_m3_capture_retest",
            "scope-withdrawal": "0136_m3_withdrawal_first_use",
            "scope-withdrawal-retest": "0137_m3_withdrawal_retest",
            "scope-staged-qualification": "0139_m3_staged_qualification",
            "scope-release-qualification": "0140_m3_release_qualification",
            "scope-release-replacement": "0141_m3_release_replacement",
            "scope-release-sealing": "0142_m3_release_sealing",
            "scope-release-acceptance": "0143_m3_release_acceptance",
            "scope-release-final": "0144_m3_release_final",
            "scope-release-supplement-replacement": "0147_m3_v58_supplement_retry",
            "scope-rollout-qualification": "0150_m3_v59_qualification",
        }.get(stage, "0128_m3_judgment_pair")
        pair = import_module("migrations.versions." + module)
        if stage == "judgment-pilot":
            prior = pair.PREVIOUS
            old_source, prior_slot, prior_run = prior.SOURCE, prior.SLOT, prior.RUN
            access = prior.PREVIOUS.ACCESS
            source, slot, run = pair.PILOT
        elif stage in {
            "scope-segments",
            "scope-capture",
            "scope-withdrawal",
            "scope-withdrawal-retest",
            "scope-staged-qualification",
            "scope-release-qualification",
            "scope-release-replacement",
            "scope-release-sealing",
            "scope-release-acceptance",
            "scope-release-final",
            "scope-release-supplement-replacement",
            "scope-rollout-qualification",
        }:
            if stage in {"scope-staged-qualification", "scope-rollout-qualification"}:
                predecessor = pair.PREDECESSOR
            elif stage == "scope-release-supplement-replacement":
                predecessor = pair.PREVIOUS.FIRST.STAGE
            else:
                predecessor = (
                    pair.PREVIOUS.FULL if stage == "scope-segments" else pair.PREVIOUS.STAGE
                )
            old_source, prior_slot, prior_run = predecessor
            access = pair.BASE.identities(old_source)[3]
            source, slot, run = pair.STAGE
        elif stage in {"scope-pilot", "scope-retest"}:
            old_source, prior_slot, prior_run = pair.PREVIOUS.PILOT
            access = pair.BASE.identities(old_source)[3]
            source, slot, run = pair.PILOT
        else:
            old_source, prior_slot, prior_run = pair.PILOT
            access = pair.BASE.identities(old_source)[3]
            source, slot, run = pair.FULL
        old_primary = pair.BASE.identities(old_source)[0]
        primary = pair.BASE.identities(source)[0]
        function = (
            "gridcrew_m3_withdrawal_opening"
            if withdrawn_predecessor
            else "gridcrew_m3_judgment_opening"
        )
        trigger_arguments = ",".join(
            f"'{v}'" for v in (source, slot, run, old_source, prior_run, primary)
        )
    scope = {k: str(uuid4()) for k in ("tenant_id", "organization_id", "workspace_id", "actor_id")}
    suite, first, second = (str(uuid4()) for _ in range(3))
    approval = dict(
        slot=prior_slot,
        run_id=prior_run,
        suite_id=suite,
        suite_version=4,
        suite_checksum="a" * 64,
        executor_id=str(uuid4()),
    )
    target = dict(model="gpt-6.1-terra", target_key=PRIMARY, credential_binding_id=str(uuid4()))
    prior = dict(
        **scope,
        id=old_primary,
        source=old_source,
        request_id=prior_run,
        schema_version=1,
        verification_status="verified",
        service_or_model_version=target["model"],
        source_kind="model_first_business_authorization_v1",
        verification_details={"approval": approval, "target": target},
    )
    verified = {
        **prior,
        "id": access,
        "source_kind": "model_account_access_v1",
        "verification_details": {"target": target, "expires_at": "2099-01-01T00:00:00Z"},
    }
    successor = {
        **prior,
        "id": primary,
        "source": source,
        "request_id": run,
        "verification_details": {
            "approval": {
                **approval,
                "slot": slot,
                "run_id": run,
                "suite_version": 5,
                "suite_checksum": "b" * 64,
            },
            "target": {**target, "credential_binding_id": str(uuid4())},
        },
    }
    tenant = {"tenant_id": scope["tenant_id"]}
    first_case = "file_verify-S09" if withdrawn_predecessor else "file_verify-N02"
    first_status = "cancelled" if withdrawn_predecessor else "completed"
    tables = {
        "evidence": [prior] if withdrawn_predecessor else [prior, verified],
        "suite_versions": [
            dict(
                **tenant,
                suite_id=suite,
                version=v,
                checksum=d * 64,
                snapshot={
                    "version": v,
                    "rules": {
                        "observer_code": d,
                        "limit": 90,
                        "scoring_code_checksum": d if checkpoint else "a",
                        "privacy_witness_verifier_checksum": d if checkpoint else "a",
                    },
                },
            )
            for v, d in [(4, "a"), (5, "b")]
        ],
        "evaluation_case_tasks": [
            dict(**tenant, run_id=prior_run, task_id=t, round_number=n, case_id=c)
            for t, n, c in [(first, 1, first_case), (second, 2, "file_verify-S09")]
        ],
        "workflow_execution_runs": [
            dict(**tenant, task_id=t, close_status=s, closed_at="2026-11-18T04:15:00Z")
            for t, s in [(first, first_status), (second, "cancelled")]
        ],
    }
    evidence_damage = [
        "DELETE FROM evidence WHERE source_kind='model_account_access_v1'",
        "UPDATE evidence SET verification_status='unverified' "
        "WHERE source_kind='model_account_access_v1'",
    ]
    if withdrawn_predecessor:
        _withdrawal_receipt_rows(tables, prior, pair.BASE.identities(old_source)[2], first)
        evidence_damage = [
            "DELETE FROM evidence WHERE source_kind='model_first_business_send_v1'",
            "DELETE FROM model_call_receipts",
            "UPDATE model_call_receipts "
            "SET body=jsonb_set(body,'{provider_request_id}','\"other-request\"')",
            "UPDATE model_calls SET state='unknown'",
            "UPDATE model_call_send_bindings "
            "SET snapshot=snapshot #- '{target,credential_binding_id}'",
            "UPDATE evidence SET workspace_id=NULL "
            "WHERE source_kind='model_transport_observation_v1'",
            "UPDATE evidence "
            "SET verification_details=jsonb_set(verification_details,'{http_status}','429') "
            "WHERE source_kind='model_transport_observation_v1'",
            "UPDATE evidence SET verification_status='unverified' "
            "WHERE source_kind='model_usage_estimate_v1'",
        ]
    journal_delete = []
    if stage in {"judgment-run", "scope-run"} or withdrawn_predecessor:
        tables["evaluation_runs"] = [dict(**tenant, id=prior_run, checksum="c" * 64)]
        tables["evidence"].append(
            {
                **prior,
                "id": str(uuid4()),
                "source_kind": "evaluation_journal_closing_v1",
                "verification_details": {
                    "receipt": {"run_id": prior_run, "run_checksum": "c" * 64}
                },
            }
        )
        journal_delete = ["DELETE FROM evidence WHERE source_kind='evaluation_journal_closing_v1'"]
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as db:
            if stage in {
                "scope-retest",
                "scope-run",
                "scope-segments",
                "scope-capture",
                "scope-withdrawal",
                "scope-withdrawal-retest",
                "scope-staged-qualification",
                "scope-release-qualification",
                "scope-release-replacement",
                "scope-release-sealing",
                "scope-release-acceptance",
                "scope-release-final",
                "scope-release-supplement-replacement",
                "scope-rollout-qualification",
            }:
                definition = await db.scalar(
                    text(
                        "SELECT pg_get_triggerdef(oid) FROM pg_trigger "
                        "WHERE tgrelid='public.evidence'::regclass AND tgname=:name"
                    ),
                    {"name": f"trg_m3_{slot}"},
                )
                assert definition and run in definition and prior_run in definition
                if stage in {
                    "scope-staged-qualification",
                    "scope-release-qualification",
                    "scope-release-replacement",
                    "scope-release-sealing",
                    "scope-release-acceptance",
                    "scope-release-final",
                    "scope-release-supplement-replacement",
                    "scope-rollout-qualification",
                }:
                    assert function in definition
            await _local_rows(db, tables)
            insert = text(
                "INSERT INTO pg_temp.evidence SELECT * FROM "
                "jsonb_populate_record(NULL::public.evidence,CAST(:doc AS jsonb))"
            )
            if stage == "scope-withdrawal-retest":
                # The original one-attempt slot stays closed even with valid history.
                async with db.begin_nested() as retired:
                    await db.execute(
                        text(
                            "CREATE TRIGGER spent BEFORE INSERT ON pg_temp.evidence FOR EACH ROW "
                            "EXECUTE FUNCTION gridcrew_m3_withdrawal_retest_opening()"
                        )
                    )
                    with pytest.raises(
                        DBAPIError, match="single withdrawal registration attempt has ended"
                    ):
                        await db.execute(insert, {"doc": json.dumps(successor)})
                    await retired.rollback()
            await db.execute(
                text(
                    "CREATE TRIGGER scoring BEFORE INSERT ON pg_temp.evidence "
                    f"FOR EACH ROW EXECUTE FUNCTION {function}({trigger_arguments})"
                )
            )
            for mutation in [
                *journal_delete,
                *evidence_damage,
                "UPDATE workflow_execution_runs SET closed_at=NULL WHERE task_id=:first_task",
                "UPDATE suite_versions SET snapshot=jsonb_set(snapshot,'{rules,limit}','180') "
                "WHERE version=5",
            ]:
                async with db.begin_nested() as attempt:
                    await db.execute(text(mutation), {"first_task": first})
                    with pytest.raises(DBAPIError, match="verified predecessor"):
                        await db.execute(insert, {"doc": json.dumps(successor)})
                    await attempt.rollback()
            await db.execute(insert, {"doc": json.dumps(successor)})
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("suffix", "trigger_function"),
    [
        ("0150_m3_v59_qualification", "gridcrew_m3_v59_full_registration"),
        ("0151_m3_v59_requalification", "gridcrew_m3_v59_requalification_registration"),
    ],
)
async def test_v59_registration_admits_only_the_approved_full_cohort(
    suffix: str, trigger_function: str
) -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    migration = import_module(f"migrations.versions.{suffix}")
    scope = {
        field: str(uuid4())
        for field in (
            "tenant_id",
            "organization_id",
            "workspace_id",
            "employee_id",
            "release_id",
            "evaluation_context_id",
            "suite_id",
            "dataset_id",
            "requested_by",
        )
    }
    cases = [{"case_id": f"N{number:02}"} for number in range(60)]
    snapshot = {
        "complete_rounds": 3,
        "candidate": {"checksum": "a" * 64},
        "cases": cases,
        "execution_model": {"primary_target": "openai.global.terra61.none.v1"},
    }
    original = {
        **scope,
        "id": migration.ORIGINAL,
        "request_key": "old",
        "suite_version": 6,
        "dataset_version": 2,
        "snapshot": snapshot,
    }
    approved = {**original, "id": migration.RUN, "request_key": migration.KEY}
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as db:
            await _local_rows(db, {"evaluation_runs": [original]})
            await db.execute(
                text(
                    "CREATE TRIGGER v59_gate BEFORE INSERT ON pg_temp.evaluation_runs "
                    f"FOR EACH ROW EXECUTE FUNCTION {trigger_function}()"
                )
            )
            insert = text(
                "INSERT INTO pg_temp.evaluation_runs SELECT * FROM "
                "jsonb_populate_record(NULL::public.evaluation_runs,CAST(:doc AS jsonb))"
            )
            for invalid in (
                {**approved, "id": str(uuid4())},
                {**approved, "workspace_id": str(uuid4())},
                {**approved, "request_key": "outside-approval"},
                {**approved, "snapshot": {**snapshot, "supplement": {"pending": []}}},
                {**approved, "snapshot": {**snapshot, "cases": cases[:-1]}},
            ):
                with pytest.raises(DBAPIError, match="approved full cohort"):
                    async with db.begin_nested():
                        await db.execute(insert, {"doc": json.dumps(invalid)})
            await db.execute(insert, {"doc": json.dumps(approved)})
    finally:
        await engine.dispose()


async def test_zero_dispatch_checkpoint_accounts_for_every_original_and_shared_use() -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    g = import_module("migrations.versions.0127_m3_zero_dispatch_checkpoint")
    p = g.PREVIOUS
    tenant, org, space, actor, suite = (str(uuid4()) for _ in range(5))
    tasks = [str(uuid4()) for _ in range(180)]
    approval = dict(
        run_id=p.RUN, slot=p.SLOT, suite_id=suite, suite_version=6, suite_checksum="a" * 64
    )
    target = dict(model="gpt-6.1-terra", credential_binding_id=str(uuid4()))
    original = dict(
        id=p.PRIMARY,
        tenant_id=tenant,
        organization_id=org,
        workspace_id=space,
        actor_id=actor,
        source_kind="model_first_business_authorization_v1",
        verification_status="verified",
        schema_version=1,
        request_id=p.RUN,
        source=p.SOURCE,
        service_or_model_version=target["model"],
        verification_details=dict(approval=approval, target=target),
    )
    new = {
        **original,
        "id": g.PRIMARY,
        "request_id": g.RUN,
        "source": g.SOURCE,
        "verification_details": dict(
            approval={
                **approval,
                "slot": g.SLOT,
                "run_id": g.RUN,
                "suite_version": 7,
                "suite_checksum": "b" * 64,
            },
            target={**target, "credential_binding_id": str(uuid4())},
        ),
    }
    tables = {
        "evidence": [original],
        "suite_versions": [
            dict(
                tenant_id=tenant,
                suite_id=suite,
                version=v,
                checksum=d * 64,
                snapshot=dict(version=v, rules=dict(observer_code=d, limit=90)),
            )
            for v, d in ((6, "a"), (7, "b"))
        ],
        "evaluation_case_tasks": [dict(tenant_id=tenant, run_id=p.RUN, task_id=t) for t in tasks],
        "temporal_dispatch_records": [
            dict(id=str(uuid4()), tenant_id=tenant, target_id=t, kind="start", status="pending")
            for t in tasks
        ],
        "workflow_execution_chains": [],
        "activity_operations": [],
    }
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as db:
            await _local_rows(db, tables)
            await db.execute(
                text(
                    "CREATE TRIGGER zero_pending BEFORE INSERT ON pg_temp.evidence "
                    "FOR EACH ROW EXECUTE FUNCTION gridcrew_m3_zero_dispatch_checkpoint()"
                )
            )
            insert = text(
                "INSERT INTO pg_temp.evidence SELECT * FROM "
                "jsonb_populate_record(NULL::public.evidence,CAST(:doc AS jsonb))"
            )
            for mutation, params in (
                ("DELETE FROM temporal_dispatch_records WHERE target_id=:t", {"t": tasks[0]}),
                (
                    "UPDATE temporal_dispatch_records SET status='leased' WHERE target_id=:t",
                    {"t": tasks[0]},
                ),
                (
                    "INSERT INTO workflow_execution_chains(tenant_id,task_id) VALUES (:tenant,:t)",
                    {"tenant": tenant, "t": tasks[0]},
                ),
                (
                    "INSERT INTO activity_operations(tenant_id,task_id) VALUES (:tenant,:t)",
                    {"tenant": tenant, "t": tasks[0]},
                ),
                ("INSERT INTO evidence(id) VALUES (:id)", {"id": p.USE}),
                (
                    "UPDATE suite_versions SET snapshot=jsonb_set(snapshot,'{rules,limit}','180') "
                    "WHERE version=7",
                    {},
                ),
            ):
                async with db.begin_nested() as attempt:
                    await db.execute(text(mutation), params)
                    with pytest.raises(DBAPIError, match="180 pending originals"):
                        await db.execute(insert, {"doc": json.dumps(new)})
                    await attempt.rollback()
            await db.execute(insert, {"doc": json.dumps(new)})
            with pytest.raises(DBAPIError, match="superseded checkpoint"):
                async with db.begin_nested():
                    await db.execute(insert, {"doc": json.dumps({**original, "id": p.USE})})
            await db.execute(
                insert,
                {
                    "doc": json.dumps(
                        {**new, "id": p.USE, "verification_details": {"approval_id": g.PRIMARY}}
                    )
                },
            )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("slot", tuple(FORMAL_SOURCES))
async def test_formal_first_use_sql_matches_only_approved_native_inputs(slot: str) -> None:
    """Run the installed predicate on typed transaction-local row sets; no business publication."""
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    tenant, org, workspace, employee, actor, operator, release, task, later, pub, event, op = (
        uuid4() for _ in range(12)
    )
    migration = import_module("migrations.versions.0149_m3_v58_zero_send_retry")
    replacement = migration.PREVIOUS
    source_name = FORMAL_SOURCES[slot]
    primary, standby, _, access = replacement.BASE.identities(source_name)
    scope = {"tenant_id": str(tenant), "organization_id": str(org), "workspace_id": str(workspace)}
    goal, source = (
        {"artifact_id": str(uuid4()), "artifact_version": 1, "checksum": v * 64} for v in "ab"
    )
    first_doc = {
        "scope": scope,
        "requested_by": str(operator),
        "execution_principal_id": str(actor),
        "input_digest": "f" * 64,
        "publication_id": str(pub),
        "activation_event_id": str(event),
        "activation_operation_id": str(op),
        "request": {"goal_input": goal, "sources": [source]},
    }
    bind = {
        "tenant_id": str(tenant),
        "workspace_id": str(workspace),
        "employee_id": str(employee),
        "release_id": str(release),
        "activation_revision": 1,
        "round_account_id": str(uuid4()),
        "document": first_doc,
        "checksum": "c" * 64,
    }
    opening = {
        "slot": slot,
        "scope": scope,
        "task_id": str(task),
        "release_id": str(release),
        "employee_id": str(employee),
        "requester_id": str(operator),
        "executor_id": str(actor),
        "input_digest": "f" * 64,
        "binding_checksum": "c" * 64,
        "goal_input": goal,
        "source_input": source,
        "candidate_checksum": "d" * 64,
    }

    def evidence(identity: str, key: str) -> dict[str, object]:
        return {
            **scope,
            "id": identity,
            "actor_id": str(actor),
            "source_kind": "model_first_business_authorization_v1",
            "schema_version": 1,
            "verification_status": "verified",
            "source": source_name,
            "request_id": str(task),
            "verification_details": {
                "profile": "gridcrew.m3.first-business-basis.v1",
                "approval": opening,
                "target": {"provider_profile": "openai_global_chat_v1", "target_key": key},
            },
        }

    tables: dict[str, list[dict[str, Any]]] = {
        "formal_task_bindings": [{**bind, "task_id": str(t)} for t in (task, later)],
        "evidence": [evidence(primary, PRIMARY), evidence(standby, STANDBY)],
        "tasks": [
            {
                **scope,
                "id": str(task),
                "requester_principal_id": str(operator),
                "business_key": migration.BUSINESS_KEY,
            }
        ],
        "employee_release_publications": [
            {
                "tenant_id": str(tenant),
                "id": str(pub),
                "employee_id": str(employee),
                "release_id": str(release),
                "candidate_checksum": "d" * 64,
            }
        ],
        "employee_activation_events": [
            {
                **scope,
                "id": str(event),
                "employee_id": str(employee),
                "release_id": str(release),
                "operation_id": str(op),
                "revision": 1,
                "action": "activate",
            }
        ],
        "formal_schedule_occurrence_sources": [],
    }
    if slot == replacement.SLOT:
        tables["formal_task_bindings"].extend(
            {**bind, "task_id": previous}
            for previous in (replacement.ORIGINAL_TASK, migration.FAILED_TASK)
        )
        tables["tasks"].append(
            {
                **tables["tasks"][0],
                "id": migration.FAILED_TASK,
                "business_key": replacement.BUSINESS_KEY,
            }
        )
        tables["evidence"].extend(
            [
                {
                    **evidence(replacement.ORIGINAL.PRIMARY_ID, PRIMARY),
                    "source": replacement.ORIGINAL.SOURCE,
                    "request_id": replacement.ORIGINAL_TASK,
                },
                {
                    **scope,
                    "id": replacement.ORIGINAL.USE_ID,
                    "source": replacement.ORIGINAL.SOURCE,
                    "source_kind": "model_first_business_send_v1",
                    "verification_status": "verified",
                    "verification_details": {
                        "approval_id": replacement.ORIGINAL.PRIMARY_ID,
                        "task_id": replacement.ORIGINAL_TASK,
                    },
                },
            ]
        )
        tables["workflow_execution_runs"] = [
            {
                "tenant_id": str(tenant),
                "task_id": previous,
                "run_id": native_run,
                "run_generation": 1,
                "close_status": "failed",
                "close_event_id": 49,
                "closed_at": "2026-11-27T12:44:30Z",
            }
            for previous, native_run in (
                (replacement.ORIGINAL_TASK, replacement.ORIGINAL_RUN),
                (migration.FAILED_TASK, migration.FAILED_RUN),
            )
        ]
        tables["task_deliverables"] = []
        tables["model_calls"] = []
        tables["activity_operations"] = [
            {"tenant_id": str(tenant), "task_id": migration.FAILED_TASK, "operation_id": str(op)}
        ]
    try:
        async with engine.begin() as db:
            await _local_rows(db, tables)

            async def allowed(identity: object, pin: str, key: str) -> bool:
                return bool(
                    await db.scalar(
                        text("SELECT gridcrew_m3_formal_first_basis(:t,:id,:release,:pin,:key)"),
                        {"t": tenant, "id": identity, "release": release, "pin": pin, "key": key},
                    )
                )

            assert await allowed(task, primary, PRIMARY) and await allowed(task, standby, STANDBY)
            if slot == replacement.SLOT:
                for mutation, parameters in (
                    (
                        "UPDATE pg_temp.workflow_execution_runs SET close_status='completed' "
                        "WHERE task_id=:task",
                        {"task": migration.FAILED_TASK},
                    ),
                    (
                        "UPDATE pg_temp.tasks SET business_key=:key WHERE id=:task",
                        {"task": task, "key": "another-first-task"},
                    ),
                    (
                        "INSERT INTO pg_temp.model_calls (tenant_id,operation_id) VALUES (:t,:op)",
                        {"t": tenant, "op": op},
                    ),
                    (
                        "INSERT INTO pg_temp.task_deliverables (tenant_id,task_id) "
                        "VALUES (:t,:task)",
                        {"t": tenant, "task": migration.FAILED_TASK},
                    ),
                    (
                        "INSERT INTO pg_temp.evidence (tenant_id,id,verification_details) "
                        "VALUES (:t,:id,jsonb_build_object('task_id',CAST(:task AS text)))",
                        {"t": tenant, "id": migration.USE_ID, "task": migration.FAILED_TASK},
                    ),
                ):
                    async with db.begin_nested() as attempt:
                        await db.execute(text(mutation), parameters)
                        assert not await allowed(task, primary, PRIMARY)
                        await attempt.rollback()
            assert not await allowed(later, primary, PRIMARY) and not await allowed(
                later, standby, STANDBY
            )
            assert not await allowed(task, standby, PRIMARY) and not await allowed(
                uuid4(), primary, PRIMARY
            )
            await db.execute(
                text(
                    "INSERT INTO pg_temp.evidence "
                    "(id,tenant_id,organization_id,workspace_id,source_kind,verification_status) "
                    "VALUES (:id,:tenant,:org,:workspace,'model_account_access_v1','verified')"
                ),
                {"id": access, "tenant": tenant, "org": org, "workspace": workspace},
            )
            assert await allowed(later, standby, STANDBY) and not await allowed(
                later, primary, PRIMARY
            )
            await db.execute(
                text(
                    "UPDATE pg_temp.formal_task_bindings SET "
                    "document=jsonb_set(document,'{request,sources}','[]') WHERE task_id=:id"
                ),
                {"id": task},
            )
            assert not await allowed(task, primary, PRIMARY)
            await db.execute(
                text(
                    "UPDATE pg_temp.formal_task_bindings SET document=CAST(:doc AS jsonb) "
                    "WHERE task_id=:id"
                ),
                {"id": task, "doc": json.dumps(first_doc)},
            )
            await db.execute(
                text("UPDATE pg_temp.employee_activation_events SET release_id=:release"),
                {"release": uuid4()},
            )
            assert not await allowed(task, primary, PRIMARY)
    finally:
        await engine.dispose()


async def test_deployed_preparation_guard_knows_each_approved_first_business_slot() -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.connect() as connection:
            slots = (
                await connection.execute(
                    text(
                        "SELECT source,slot,primary_id,standby_id "
                        "FROM gridcrew_m3_first_business_slots()"
                    )
                )
            ).all()
            assert set(slots) == {
                (source, slot, target_basis_id(source, PRIMARY), target_basis_id(source, STANDBY))
                for slot, source in [
                    (None, SOURCE),
                    *EVALUATION_SOURCES.items(),
                    *FORMAL_SOURCES.items(),
                ]
            }
            body = await connection.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE "
                    "oid='gridcrew_model_preparation_graph()'::regprocedure"
                )
            )
            assert "gridcrew_m3_evaluation_first_basis(" in body
            assert "gridcrew_m3_formal_first_basis(" in body
            for _, _, primary_id, _ in slots:
                assert not await connection.scalar(
                    text(
                        "SELECT gridcrew_m3_evaluation_first_basis(:t,:task,:release,:id,:target)"
                    ),
                    dict(t=uuid4(), task=uuid4(), release=uuid4(), id=primary_id, target=PRIMARY),
                )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("run", "module"),
    [
        (FILE_APPROVAL_WITHDRAWAL, "0136_m3_withdrawal_first_use"),
        (FILE_WITHDRAWAL_RETEST, "0137_m3_withdrawal_retest"),
    ],
)
async def test_withdrawal_dispatch_remains_single_after_primary_account_confirmation(
    run: UUID, module: str
) -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    tenant = str(uuid4())
    rows = [
        dict(
            tenant_id=tenant,
            run_id=str(run),
            task_id=str(uuid4()),
            round_number=n,
            case_id=f"file_verify-{case}",
        )
        for n in (1, 2, 3)
        for case in ("S09", "N02", *(f"case-{i}" for i in range(58)))
    ]
    guard = import_module(f"migrations.versions.{module}")
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as db:
            await _local_rows(db, {"evaluation_case_tasks": rows, "evidence": []})
            query = select(EvaluationCaseTask.round_number, EvaluationCaseTask.case_id).where(
                first_business_dispatch_allowed()
            )
            for identity, kind in [
                (guard.PRIMARY, "model_first_business_authorization_v1"),
                (guard.ACCESS, "model_account_access_v1"),
            ]:
                await db.execute(
                    text(
                        "INSERT INTO evidence "
                        "(id,tenant_id,request_id,source_kind,verification_status) "
                        "VALUES (:id,:t,:r,:k,'verified')"
                    ),
                    dict(id=identity, t=tenant, r=str(run), k=kind),
                )
                assert (await db.execute(query)).tuples().all() == [(1, "file_verify-S09")]
    finally:
        await engine.dispose()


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
            "target_key": "synthetic-test-target",
            "sent_at": "2026-10-25T01:00:01Z",
            "lease_until": "2026-10-25T01:01:00Z",
        },
        "c": {
            "request_hash": "a" * 64,
            "request_body": {
                "max_input_tokens": 8000,
                "context": {"actor_principal_id": str(uuid4())},
            },
            "deadline": "2026-10-25T01:02:00Z",
        },
        "o": {
            "external_receipt": {
                "profile": "gridcrew.model.preparation.v2",
                "request_hash": "a" * 64,
                "messages_checksum": "d" * 64,
            }
        },
        "t": {"id": str(uuid4()), "organization_id": organization, "workspace_id": workspace},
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
        "p": {
            "snapshot": {
                "definition": {
                    "input_verification": "observed_usage_reference_v2",
                    "max_repairs": 1,
                }
            }
        },
    }


async def _native_input_graph_rejects(
    rows: dict[str, Any],
    repair_evidence: list[dict[str, Any]] | None = None,
    source_receipts: list[dict[str, Any]] | None = None,
) -> bool:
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
            predicate = body.split(marker, 1)[1].split("\n    )", 1)[0].strip()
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
                f"jsonb_populate_record(NULL::public.{table}, CAST(:{alias} AS jsonb)) {alias}"
                for alias, table in tables.items()
            )
            result = await connection.scalar(
                text(
                    "WITH evidence AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed DDL
                    "NULL::public.evidence, CAST(:repair_evidence AS jsonb))), "
                    "model_call_receipts AS (SELECT * FROM jsonb_populate_recordset("
                    "NULL::public.model_call_receipts, CAST(:source_receipts AS jsonb))) "
                    "SELECT " + predicate + " FROM " + sources
                ),
                {
                    **{key: json.dumps(value) for key, value in rows.items()},
                    "repair_evidence": json.dumps(repair_evidence or []),
                    "source_receipts": json.dumps(source_receipts or []),
                },
            )
            assert type(result) is bool
            return result
    finally:
        await engine.dispose()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("fault", [None, "fence", "payload_checksum"])
async def test_commit_guard_checks_the_complete_graph_after_a_valid_prefix(
    version: int, fault: str | None
) -> None:
    """Real deferred trigger over typed temporary SQL fixtures; no model/native Task proof."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    tables = {
        "b": "model_call_send_bindings",
        "a": "model_call_attempts",
        "c": "model_calls",
        "o": "activity_operations",
        "t": "tasks",
        "e": "evidence",
        "p": "model_policy_versions",
    }

    async def commit_fixture() -> None:
        async with engine.begin() as connection:
            for table in tables.values():
                await connection.execute(
                    text(f"CREATE TEMP TABLE {table} AS SELECT * FROM public.{table} WITH NO DATA")  # noqa: S608 -- fixed test tables
                )
            for number in range(2):
                rows = _input_graph_rows(version)
                tenant, call = rows["b"]["tenant_id"], rows["b"]["call_id"]
                operation, policy = str(uuid4()), str(uuid4())
                rows["b"]["attempt_number"] = 1
                rows["a"].update(tenant_id=tenant, call_id=call)
                rows["c"].update(
                    tenant_id=tenant,
                    id=call,
                    operation_id=operation,
                    model_policy_id=policy,
                    model_policy_version=1,
                )
                rows["o"].update(tenant_id=tenant, operation_id=operation, task_id=rows["t"]["id"])
                rows["t"]["tenant_id"] = tenant
                rows["e"]["tenant_id"] = tenant
                rows["p"].update(tenant_id=tenant, object_id=policy, version=1)
                if number == 1 and fault is not None:
                    rows["e"]["verification_details"][fault] = 2 if fault == "fence" else "f" * 64
                for alias, table in tables.items():
                    await connection.execute(
                        text(
                            f"INSERT INTO {table} SELECT * FROM jsonb_populate_record("  # noqa: S608 -- fixed typed test tables
                            f"NULL::pg_temp.{table}, CAST(:row AS jsonb))"
                        ),
                        {"row": json.dumps(rows[alias])},
                    )
            await connection.execute(text("CREATE TEMP TABLE input_guard_probe (id integer)"))
            await connection.execute(
                text(
                    "CREATE CONSTRAINT TRIGGER input_guard_probe_check AFTER INSERT "
                    "ON input_guard_probe DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
                    "EXECUTE FUNCTION public.gridcrew_model_input_binding_graph()"
                )
            )
            await connection.execute(text("INSERT INTO input_guard_probe VALUES (1)"))
            # Exiting the transaction runs the original installed deferred function.

    try:
        if fault is None:
            await commit_fixture()
        else:
            with pytest.raises(DBAPIError, match="model send differs from captured input"):
                await commit_fixture()
    finally:
        await engine.dispose()


async def test_commit_plan_migration_round_trip_preserves_function_identity_and_guards() -> None:
    migration = import_module("migrations.versions.0100_m3_commit_query_plans")
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    query = text(
        "SELECT oid::bigint,proowner::bigint,proacl::text,prosecdef,prosrc FROM pg_proc "
        "WHERE oid='public.gridcrew_model_input_binding_graph()'::regprocedure"
    )
    indexes = ("ix_model_budget_links_account", "ix_model_budget_settlement_reservation_kind")

    def apply(connection: Connection, down: bool) -> None:
        config = Config(ROOT / "migrations/alembic.ini")
        with EnvironmentContext(config, ScriptDirectory.from_config(config)) as environment:
            environment.configure(connection=connection)
            with Operations.context(environment.get_context()):
                (migration.downgrade if down else migration.upgrade)()

    try:
        async with engine.connect() as connection:
            original = (await connection.execute(query)).one()
            assert original.prosrc == migration.updated_body()
            for name in indexes:
                assert await connection.scalar(text("SELECT to_regclass(:name)"), {"name": name})
            # Later immutable Role5 history correctly blocks a whole-database
            # downgrade. Test this exact historical DDL in a rollback instead.
            await connection.run_sync(apply, True)
            old = (await connection.execute(query)).one()
            assert old[:-1] == original[:-1] and old.prosrc == migration.original_body()
            for name in indexes:
                assert (
                    await connection.scalar(text("SELECT to_regclass(:name)"), {"name": name})
                    is None
                )
            await connection.run_sync(apply, False)
            assert (await connection.execute(query)).one() == original
            assert (
                await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
            )
            await connection.rollback()
            assert (await connection.execute(query)).one() == original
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


def _estimated_repair_graph_rows() -> tuple[
    dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]
]:
    """Synthetic native SQL metadata, not a real validation, repair or execution permit."""
    rows = _input_graph_rows(2)
    rows["a"].update(number=2, fence=2)
    details = rows["e"]["verification_details"]
    details.update(attempt=2, fence=2)
    details["input_estimate"]["messages_checksum"] = "f" * 64
    tenant, call, task = rows["b"]["tenant_id"], rows["b"]["call_id"], rows["t"]["id"]
    repair, validation, receipt, collector = (str(uuid4()) for _ in range(4))
    identity = {"run_generation": 1, "input_revision": 1, "context_checksum": "1" * 64}
    source = {
        "evidence_id": validation,
        "evidence_checksum": "2" * 64,
        "receipt_id": receipt,
        "call_id": call,
        "result": "invalid",
        "reason_code": "agent.structure.schema_validation",
        "identity": identity,
    }
    common = {
        "tenant_id": tenant,
        "organization_id": rows["t"]["organization_id"],
        "workspace_id": rows["t"]["workspace_id"],
        "verification_status": "verified",
        "schema_version": 1,
        "actor_id": collector,
    }
    bound = "2026-10-25T00:59:59Z"
    checked = "2026-10-25T00:59:58Z"
    repair_row = {
        **common,
        "id": repair,
        "source_kind": "model_structured_repair_v1",
        "source": "gridcrew.model.structured-repair.v1",
        "request_id": repair,
        "service_or_model_version": "3" * 64,
        "data_time": bound,
        "verification_details": {
            "profile": "gridcrew.model.structured-repair.v1",
            "tenant_id": tenant,
            "call_id": call,
            "task_id": task,
            "request_hash": "a" * 64,
            "attempt": 2,
            "fence": 2,
            "target_key": "synthetic-test-target",
            "collector_id": collector,
            "checker_checksum": "3" * 64,
            "candidate_checksum": "4" * 64,
            "bound_at": bound,
            "source_attempt": 1,
            "source": source,
        },
    }
    validation_row = {
        **common,
        "id": validation,
        "source_kind": "agent_decision_validation_v1",
        "source": "gridcrew.agent-runtime.decision-validation.v1",
        "request_id": validation,
        "checksum": "2" * 64,
        "data_time": checked,
        "verification_details": {
            "profile": "gridcrew.agent.decision-validation.v1",
            "tenant_id": tenant,
            "call_id": call,
            "task_id": task,
            "request_hash": "a" * 64,
            "result": "invalid",
            "reason_code": source["reason_code"],
            "identity": identity,
            "candidate_checksum": "4" * 64,
            "checker_checksum": "3" * 64,
            "receipt_id": receipt,
            "receipt_checksum": "5" * 64,
            "checked_at": checked,
        },
    }
    receipt_row = {
        "id": receipt,
        "tenant_id": tenant,
        "call_id": call,
        "attempt_number": 1,
        "checksum": "5" * 64,
        "body": {
            "request_hash": "a" * 64,
            "error": {"reason_code": "model.semantic_validation_required"},
        },
    }
    return rows, [repair_row, validation_row], [receipt_row]


@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "missing_repair",
        "missing_validation",
        "missing_receipt",
        "tenant",
        "workspace",
        "task",
        "call",
        "attempt",
        "fence",
        "target",
        "collector",
        "collector_equals_actor",
        "bound_after_capture",
        "source_attempt_same",
        "source_result_valid",
        "reason_nonstructural",
        "validation_checksum",
        "validation_result_valid",
        "validation_identity",
        "validation_candidate",
        "validation_checker",
        "receipt_checksum",
        "receipt_hash",
        "receipt_reason",
        "policy_repairs_disabled",
    ],
)
async def test_native_estimated_repair_requires_original_scoped_validation_and_receipt(
    fault: str,
) -> None:
    rows, evidence, receipts = _estimated_repair_graph_rows()
    repair, validation = evidence
    doc, original = repair["verification_details"], validation["verification_details"]
    if fault == "missing_repair":
        evidence = [validation]
    elif fault == "missing_validation":
        evidence = [repair]
    elif fault == "missing_receipt":
        receipts = []
    elif fault in {"tenant", "workspace"}:
        repair[fault + "_id"] = str(uuid4())
    elif fault in {"task", "call"}:
        doc[fault + "_id"] = str(uuid4())
    elif fault in {"attempt", "fence"}:
        doc[fault] = 3
    elif fault == "target":
        doc["target_key"] = "different-target"
    elif fault == "collector":
        doc["collector_id"] = str(uuid4())
    elif fault == "collector_equals_actor":
        repair["actor_id"] = doc["collector_id"] = rows["c"]["request_body"]["context"][
            "actor_principal_id"
        ]
    elif fault == "bound_after_capture":
        repair["data_time"] = doc["bound_at"] = "2026-10-25T01:00:00.500000Z"
    elif fault == "source_attempt_same":
        doc["source_attempt"] = receipts[0]["attempt_number"] = 2
    elif fault == "source_result_valid":
        doc["source"]["result"] = "checked_candidate"
    elif fault == "reason_nonstructural":
        doc["source"]["reason_code"] = original["reason_code"] = "agent.authorization_denied"
    elif fault == "validation_checksum":
        validation["checksum"] = "6" * 64
    elif fault == "validation_result_valid":
        original["result"] = "checked_candidate"
    elif fault == "validation_identity":
        original["identity"] = {**original["identity"], "run_generation": 2}
    elif fault in {"validation_candidate", "validation_checker"}:
        original[fault.removeprefix("validation_") + "_checksum"] = "6" * 64
    elif fault == "receipt_checksum":
        receipts[0]["checksum"] = "6" * 64
    elif fault == "receipt_hash":
        receipts[0]["body"]["request_hash"] = "6" * 64
    elif fault == "receipt_reason":
        receipts[0]["body"]["error"]["reason_code"] = "model.unknown"
    elif fault == "policy_repairs_disabled":
        rows["p"]["snapshot"]["definition"]["max_repairs"] = 0
    assert await _native_input_graph_rejects(rows, evidence, receipts) is (fault != "valid")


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


def _decision_graph_rows(version: int) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Typed SQL metadata only; no model response or execution approval is fabricated."""
    rows = _input_graph_rows(version)
    tenant, call, task = rows["b"]["tenant_id"], rows["b"]["call_id"], rows["t"]["id"]
    operation, receipt, observed = (str(uuid4()) for _ in range(3))
    context = {
        "release": {"checksum": "a" * 64},
        "input_revision": 1,
        "input_digest": "b" * 64,
        "run_generation": 1,
    }
    rows["c"].update(
        id=call, tenant_id=tenant, operation_id=operation, request_body={"context": context}
    )
    rows["o"].update(tenant_id=tenant, operation_id=operation, task_id=task)
    rows["t"]["tenant_id"] = tenant
    rows["b"]["attempt_number"] = 1
    rows["e"]["tenant_id"] = tenant
    observation = {
        "id": observed,
        "tenant_id": tenant,
        "organization_id": rows["t"]["organization_id"],
        "workspace_id": rows["t"]["workspace_id"],
        "source_kind": "model_transport_observation_v1",
        "verification_status": "verified",
        "checksum": "e" * 64,
        "data_time": "2026-10-25T01:00:03Z",
        "verification_details": {"call_id": call, "attempt": 1},
    }
    probe = {
        "tenant_id": tenant,
        "organization_id": rows["t"]["organization_id"],
        "workspace_id": rows["t"]["workspace_id"],
        "data_time": "2026-10-25T01:00:04Z",
        "verification_details": {
            "receipt_id": receipt,
            "receipt_checksum": "f" * 64,
            "call_id": call,
            "task_id": task,
            "request_hash": rows["c"]["request_hash"],
            "identity": {
                "release_checksum": "a" * 64,
                "input_revision": 1,
                "input_digest": "b" * 64,
                "run_generation": 1,
            },
            "input_evidence_id": rows["e"]["id"],
            "input_evidence_checksum": rows["e"]["checksum"],
            "observation_evidence_id": observed,
            "observation_evidence_checksum": observation["checksum"],
        },
    }
    sources = {
        "model_calls": [rows["c"]],
        "activity_operations": [rows["o"]],
        "tasks": [rows["t"]],
        "model_call_send_bindings": [rows["b"]],
        "evidence": [rows["e"], observation],
        "model_call_receipts": [
            {
                "id": receipt,
                "tenant_id": tenant,
                "call_id": call,
                "attempt_number": 1,
                "checksum": "f" * 64,
                "body": {"evidence_ids": [observed]},
            }
        ],
    }
    return probe, sources


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "tenant",
        "organization",
        "workspace",
        "receipt",
        "receipt_hash",
        "request",
        "release",
        "input_revision",
        "input_digest",
        "generation",
        "input_hash",
        "binding_hash",
        "input_kind",
        "input_unverified",
        "observation_hash",
        "observation_scope",
        "observation_attempt",
        "observation_clock",
        "receipt_observation",
    ],
)
async def test_native_agent_validation_binds_counted_and_estimated_original_graph(
    version: int,
    fault: str,
) -> None:
    probe, sources = _decision_graph_rows(version)
    details = probe["verification_details"]
    if fault in {"tenant", "organization", "workspace"}:
        probe[fault + "_id"] = str(uuid4())
    elif fault == "receipt":
        details["receipt_id"] = str(uuid4())
    elif fault == "receipt_hash":
        details["receipt_checksum"] = "0" * 64
    elif fault == "request":
        details["request_hash"] = "0" * 64
    elif fault in {"release", "input_revision", "input_digest", "generation"}:
        key = {"release": "release_checksum", "generation": "run_generation"}.get(fault, fault)
        details["identity"][key] = 2 if key in {"input_revision", "run_generation"} else "0" * 64
    elif fault == "input_hash":
        details["input_evidence_checksum"] = "0" * 64
    elif fault == "binding_hash":
        sources["model_call_send_bindings"][0]["input_evidence_checksum"] = "0" * 64
    elif fault == "input_kind":
        sources["evidence"][0]["source_kind"] = "untrusted_model_input"
    elif fault == "input_unverified":
        sources["evidence"][0]["verification_status"] = "unverified"
    elif fault == "observation_hash":
        details["observation_evidence_checksum"] = "0" * 64
    elif fault == "observation_scope":
        sources["evidence"][1]["workspace_id"] = str(uuid4())
    elif fault == "observation_attempt":
        sources["evidence"][1]["verification_details"]["attempt"] = 2
    elif fault == "observation_clock":
        sources["evidence"][1]["data_time"] = "2026-10-25T01:00:05Z"
    elif fault == "receipt_observation":
        sources["model_call_receipts"][0]["body"]["evidence_ids"] = [str(uuid4())]
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.connect() as connection:
            body = await connection.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE oid="
                    "'gridcrew_agent_decision_evidence_graph()'::regprocedure"
                )
            )
            query = body.split("IF NOT EXISTS (", 1)[1].split("\n    ) THEN", 1)[0]
            query = query.replace("NEW.", "probe.")
            ctes = ",".join(
                f"{table} AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed table map
                f"NULL::public.{table},CAST(:{table} AS jsonb)))"
                for table in sources
            )
            result = await connection.scalar(
                text(
                    "WITH " + ctes + " SELECT EXISTS (" + query + ") "
                    "FROM jsonb_populate_record(NULL::public.evidence,CAST(:probe AS jsonb)) probe"
                ),
                {"probe": json.dumps(probe), **{k: json.dumps(v) for k, v in sources.items()}},
            )
            assert result is (fault == "valid")
    finally:
        await engine.dispose()


def _preparation_shape(version: int) -> dict[str, Any]:
    tenant, operation, task, release = (str(uuid4()) for _ in range(4))
    doc = {
        "profile": f"gridcrew.model.preparation.v{version}",
        "tenant_id": tenant,
        "operation_id": operation,
        "task_id": task,
        "request_hash": "a" * 64,
        "messages_checksum": "b" * 64,
        "reservation_id": str(uuid4()),
        "amount_cny": "0.4",
        "quote_pins": [{}, {}],
    }
    if version == 1:
        doc.update(counter_profiles=["synthetic-counter"] * 2, count_checksums=["c" * 64] * 2)
    else:
        doc.update(
            estimate_profiles=["gridcrew.model.visible-utf8-estimate.v1"] * 2,
            estimate_checksums=["c" * 64] * 2,
        )
    return {
        "tenant_id": tenant,
        "operation_id": operation,
        "task_id": task,
        "operation_type": "model_call",
        "target_type": "employee_release",
        "target_id": release,
        "request_hash": "a" * 64,
        "result_digest": "d" * 64,
        "external_receipt": doc,
        "state": "claimed",
        "first_run_id": "synthetic-native-shape",
        "attempt_count": 0,
    }


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    "fault",
    [
        "valid_shape",
        "tenant",
        "task",
        "operation",
        "request",
        "result",
        "messages",
        "pins",
        "measurement",
        "checksums",
    ],
)
async def test_native_preparation_checks_both_shapes_before_actual_funds(
    version: int,
    fault: str,
) -> None:
    """Invoke the installed trigger on a temporary row; no public guard is disabled."""
    row = _preparation_shape(version)
    doc = row["external_receipt"]
    if fault in {"tenant", "task", "operation"}:
        doc[fault + "_id"] = str(uuid4())
    elif fault == "request":
        doc["request_hash"] = "0" * 64
    elif fault == "result":
        row["result_digest"] = None
    elif fault == "messages":
        doc["messages_checksum"] = None
    elif fault == "pins":
        doc["quote_pins"] = [{}]
    elif fault == "measurement":
        doc["counter_profiles" if version == 1 else "estimate_profiles"] = None
    elif fault == "checksums":
        doc["count_checksums" if version == 1 else "estimate_checksums"] = None
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "CREATE TEMP TABLE m3_preparation_shape_probe AS "
                    "SELECT * FROM public.activity_operations WITH NO DATA"
                )
            )
            await connection.execute(
                text(
                    "CREATE TRIGGER preparation_shape_probe BEFORE INSERT "
                    "ON m3_preparation_shape_probe FOR EACH ROW "
                    "EXECUTE FUNCTION gridcrew_model_preparation_graph()"
                )
            )
            expected = (
                "actual funds" if fault == "valid_shape" else "invalid model preparation shape"
            )
            with pytest.raises(DBAPIError, match=expected):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO m3_preparation_shape_probe SELECT * FROM "
                            "jsonb_populate_record(NULL::public.activity_operations,"
                            "CAST(:row AS jsonb))"
                        ),
                        {"row": json.dumps(row)},
                    )
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "fault", ["missing", "count_field", "profile", "checksum_type", "checksum"]
)
async def test_native_estimated_preparation_rejects_false_counting_and_invalid_estimates(
    fault: str,
) -> None:
    row = _preparation_shape(2)
    doc = row["external_receipt"]
    if fault == "missing":
        del doc["estimate_checksums"]
    elif fault == "count_field":
        doc["counter_profiles"] = ["not-a-real-counter"] * 2
    elif fault == "profile":
        doc["estimate_profiles"][1] = "synthetic-pretend-counter"
    elif fault == "checksum_type":
        doc["estimate_checksums"][1] = None
    else:
        doc["estimate_checksums"][1] = "not-a-checksum"
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "CREATE TEMP TABLE m3_preparation_invalid_probe AS "
                    "SELECT * FROM public.activity_operations WITH NO DATA"
                )
            )
            await connection.execute(
                text(
                    "CREATE TRIGGER preparation_invalid_probe BEFORE INSERT "
                    "ON m3_preparation_invalid_probe FOR EACH ROW "
                    "EXECUTE FUNCTION gridcrew_model_preparation_graph()"
                )
            )
            with pytest.raises(DBAPIError, match="invalid model preparation shape"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO m3_preparation_invalid_probe SELECT * FROM "
                            "jsonb_populate_record(NULL::public.activity_operations,"
                            "CAST(:row AS jsonb))"
                        ),
                        {"row": json.dumps(row)},
                    )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("mutation", ["lifecycle", "delete", "profile", "funds", "digest", "run"])
async def test_native_preparation_immutable_identity_allows_only_lifecycle_changes(
    version: int,
    mutation: str,
) -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "CREATE TEMP TABLE m3_preparation_guard_probe AS "
                    "SELECT * FROM public.activity_operations WITH NO DATA"
                )
            )
            await connection.execute(
                text(
                    "CREATE TRIGGER preparation_guard_probe BEFORE UPDATE OR DELETE "
                    "ON m3_preparation_guard_probe FOR EACH ROW "
                    "EXECUTE FUNCTION gridcrew_model_preparation_guard()"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO m3_preparation_guard_probe SELECT * FROM "
                    "jsonb_populate_record(NULL::public.activity_operations,CAST(:row AS jsonb))"
                ),
                {"row": json.dumps(_preparation_shape(version))},
            )
            statements = {
                "lifecycle": "UPDATE m3_preparation_guard_probe "
                "SET state='applied',attempt_count=1",
                "delete": "DELETE FROM m3_preparation_guard_probe",
                "profile": "UPDATE m3_preparation_guard_probe SET external_receipt=NULL",
                "funds": "UPDATE m3_preparation_guard_probe SET request_hash=repeat('e',64)",
                "digest": "UPDATE m3_preparation_guard_probe SET result_digest=repeat('e',64)",
                "run": "UPDATE m3_preparation_guard_probe SET first_run_id='other-native-run'",
            }
            if mutation == "lifecycle":
                await connection.execute(text(statements[mutation]))
                assert (
                    await connection.scalar(text("SELECT state FROM m3_preparation_guard_probe"))
                    == "applied"
                )
            else:
                with pytest.raises(DBAPIError, match="model preparation is immutable"):
                    async with connection.begin_nested():
                        await connection.execute(text(statements[mutation]))
    finally:
        await engine.dispose()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "tenant",
        "access_hash",
        "price_hash",
        "unverified",
        "target",
        "access_binding",
        "wrong_price_kind",
        "public_account_claim",
        "public_billing_claim",
        "public_version",
    ],
)
async def test_native_preparation_quote_pins_preserve_original_access_and_price_kind(
    version: int,
    fault: str,
) -> None:
    """Evaluate the installed quote predicate, not a supplier or billing proof."""
    row = _preparation_shape(version)
    tenant = row["tenant_id"]
    access, price = (str(uuid4()) for _ in range(2))
    target = {"target_key": "synthetic-sql-quote"}
    pin = {
        "target": target,
        "access_evidence_id": access,
        "price_evidence_id": price,
        "access_evidence_checksum": "b" * 64,
        "price_evidence_checksum": "c" * 64,
    }
    source = "gridcrew.model.public-reference-price.v1"
    prices = [
        {
            "id": access,
            "tenant_id": tenant,
            "source_kind": "model_account_access_v1",
            "checksum": "b" * 64,
            "verification_status": "verified",
            "verification_details": {"target": target},
        },
        {
            "id": price,
            "tenant_id": tenant,
            "source_kind": "model_account_price_v1"
            if version == 1
            else "model_public_reference_price_v1",
            "source": source,
            "schema_version": 1,
            "checksum": "c" * 64,
            "verification_status": "verified",
            "verification_details": {
                "profile": source,
                "target": target,
                "access_evidence_checksum": "b" * 64,
                "status": "public_reference_only",
                "account_price_verified": False,
                "account_billing_verified": False,
            },
        },
    ]
    if fault == "tenant":
        prices[1]["tenant_id"] = str(uuid4())
    elif fault in {"access_hash", "price_hash"}:
        pin["access_evidence_checksum" if fault == "access_hash" else "price_evidence_checksum"] = (
            "d" * 64
        )
    elif fault == "unverified":
        prices[1]["verification_status"] = "unverified"
    elif fault == "target":
        prices[1]["verification_details"]["target"] = {"target_key": "different-target"}
    elif fault == "access_binding":
        prices[1]["verification_details"]["access_evidence_checksum"] = "d" * 64
    elif fault == "wrong_price_kind":
        prices[1]["source_kind"] = "untrusted_price"
    elif fault.startswith("public_"):
        # A v1 preparation cannot acquire a public-reference price through any branch.
        prices[1]["source_kind"] = "model_public_reference_price_v1"
        if fault == "public_account_claim":
            prices[1]["verification_details"]["account_price_verified"] = True
        elif fault == "public_billing_claim":
            prices[1]["verification_details"]["account_billing_verified"] = True
        else:
            prices[1]["schema_version"] = 2
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_url())
    try:
        async with engine.connect() as connection:
            body = await connection.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE oid="
                    "'gridcrew_model_preparation_graph()'::regprocedure"
                )
            )
            query = body.rsplit("IF NOT EXISTS (", 1)[1].split("\n        ) THEN", 1)[0]
            query = query.replace("NEW.", "probe.").replace("d->", "probe.external_receipt->")
            query = query.replace("pin->", "(CAST(:pin AS jsonb))->")
            result = await connection.scalar(
                text(
                    "WITH evidence AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed SQL
                    "NULL::public.evidence,CAST(:evidence AS jsonb))) SELECT EXISTS ("
                    + query
                    + ") "
                    "FROM jsonb_populate_record(NULL::public.activity_operations,"
                    "CAST(:row AS jsonb)) probe"
                ),
                {"pin": json.dumps(pin), "row": json.dumps(row), "evidence": json.dumps(prices)},
            )
            assert result is (fault == "valid")
    finally:
        await engine.dispose()


async def test_evidence_reference_lookups_use_bounded_equality_indexes() -> None:
    await asyncio.to_thread(migrate, owned_url(), M3_HEAD)
    engine = create_async_engine(owned_runtime_url())
    try:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text("""
                    SELECT idx.relname, am.amname, i.indisvalid,
                        pg_get_expr(i.indexprs, i.indrelid), pg_get_expr(i.indpred, i.indrelid)
                    FROM pg_index i
                    JOIN pg_class idx ON idx.oid = i.indexrelid
                    JOIN pg_am am ON am.oid = idx.relam
                    WHERE i.indrelid = 'evidence'::regclass
                      AND idx.relname IN ('ix_evidence_task_reference','ix_evidence_call_reference')
                """)
            )
            actual = {
                name: (method, valid, expression, predicate)
                for name, method, valid, expression, predicate in rows
            }
            assert set(actual) == {"ix_evidence_task_reference", "ix_evidence_call_reference"}
            for kind in ("task", "call"):
                method, valid, expression, predicate = actual[f"ix_evidence_{kind}_reference"]
                assert method == "hash" and valid
                assert f"'{kind}_id'" in expression and "verification_details" in expression
                assert expression in predicate and "IS NOT NULL" in predicate
    finally:
        await engine.dispose()
