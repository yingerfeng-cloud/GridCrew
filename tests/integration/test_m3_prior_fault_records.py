"""0090 public-table SQL guard tests; rollback-only metadata, never S3/E2E acceptance.

No trigger is disabled and no temporary shadow table substitutes for the real
registry, Dataset, Artifact or Evidence tables. The deferred twenty-source graph
is intentionally absent, so every transaction is rolled back, never committed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_contracts.prior_fault_observations import (
    PriorFaultDocumentFailureV1,
    PriorFaultObservationV1,
    PriorFaultProbeRequestV1,
    prior_fault_observation_identity,
)
from gridcrew_contracts.prior_fault_records import (
    CapturePriorFaultRequestV1,
    PriorFaultIntentV1,
    PriorFaultRecordV1,
)
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor, payload_checksum
from gridcrew_domain.registry import DeploymentBinding, RegistryDefinition
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.prior_fault_probe_v1 import prior_fault_probe_binding_v1
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration.test_m3_environment_api import _insert_environment_snapshot
from tests.integration.test_m3_explicit_case_request_constraints import (
    artifact_metadata,
    dataset_statement_scope,
    insert_version,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import seed_object

pytestmark = pytest.mark.integration


async def registry_version(
    c: AsyncConnection,
    ctx: Context,
    binding: DeploymentBinding,
    input_schema: dict[str, Any],
    output_schema: dict[str, Any],
    scope: AssetScopeContract,
    dependencies: tuple[DependencyDescriptor, ...] = (),
) -> tuple[AssetVersionContract, dict[str, Any]]:
    """Real parent/version insert with the deployed descriptor, without invoking an API."""
    stable, versions = (
        ("connectors", "connector_versions")
        if binding.kind.value == "connector"
        else ("tools", "tool_versions")
    )
    identity = await seed_object(
        c, stable, ctx.ids, organization=ctx.ids["organization"], workspace=ctx.ids["workspace"]
    )
    definition = RegistryDefinition(
        "Prior fault SQL metadata fixture",
        json.dumps(input_schema),
        json.dumps(output_schema),
        binding,
        "{}",
        dependencies,
    ).to_payload()
    body = {
        "kind": binding.kind.value,
        "scope": scope.model_dump(mode="json"),
        "object_id": str(identity),
        "version": 1,
        "definition": definition,
    }
    sha = payload_checksum(body)
    await c.execute(
        text(
            f"INSERT INTO {versions} "  # noqa: S608 -- fixed pair above
            "(tenant_id,object_id,version,snapshot,checksum,created_by) "
            "VALUES (:tenant,:id,1,CAST(:body AS jsonb),:sha,:owner)"
        ),
        {**ctx.ids, "id": identity, "body": json.dumps(body), "sha": sha},
    )
    await c.execute(
        text(f"UPDATE {stable} SET current_version=1 WHERE tenant_id=:tenant AND id=:id"),  # noqa: S608
        {**ctx.ids, "id": identity},
    )
    ref = AssetVersionContract(
        kind=binding.kind.value, scope=scope, object_id=identity, version=1, checksum=sha
    )
    descriptor = {
        "reference": ref.model_dump(mode="json"),
        **{
            key: getattr(binding, key)
            for key in (
                "binding_id",
                "implementation_digest",
                "input_schema_checksum",
                "output_schema_checksum",
            )
        },
    }
    return ref, descriptor


@asynccontextmanager
async def record_scope(
    ctx: Context,
    *,
    case_id: str = "file_verify-S05",
    request_version: Literal[3, 4] = 3,
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any]]]:
    async with dataset_statement_scope(ctx) as (c, p, dataset):
        dataset["request_manifest"] = synthetic_request_manifest(
            version=request_version
        ).model_dump(mode="json")
        await insert_version(c, p, dataset)
        scope = AssetScopeContract(
            tenant_id=ctx.ids["tenant"],
            organization_id=ctx.ids["organization"],
            workspace_id=ctx.ids["workspace"],
        )
        cb, tb = document_connector_binding(), prior_fault_probe_binding_v1()
        connector, descriptor = await registry_version(
            c,
            ctx,
            cb,
            DocumentReadInput.model_json_schema(),
            DocumentReadOutput.model_json_schema(),
            scope,
        )
        tool, _ = await registry_version(
            c,
            ctx,
            tb,
            PriorFaultProbeRequestV1.model_json_schema(),
            PriorFaultObservationV1.model_json_schema(),
            scope,
            (
                DependencyDescriptor(
                    asset_reference_from_contract(connector),
                    cb.binding_id,
                    cb.implementation_digest,
                    cb.input_schema_checksum,
                    cb.output_schema_checksum,
                ),
            ),
        )
        target = ConnectorTarget(
            "prior-fault.sql.metadata",
            AssetScope(ctx.ids["tenant"], ctx.ids["organization"], ctx.ids["workspace"]),
            "http://127.0.0.1:18082",
        )
        env = StoredConnectorEnvironmentSnapshot.model_validate(
            {
                "scope": scope.model_dump(mode="json"),
                "object_id": str(uuid4()),
                "version": 1,
                "definition": {
                    "name": "Prior fault SQL metadata environment",
                    "connector": descriptor,
                    "dependencies": [descriptor],
                    "target": target.payload(),
                    "target_checksum": target.checksum,
                    "endpoint_allowlist_checksum": payload_checksum([target.origin]),
                },
            }
        ).model_dump(mode="json")
        env_id = await _insert_environment_snapshot(ctx, c, env)
        probe = PriorFaultProbeRequestV1(
            tool=tool,
            read=ConnectorDiagnosticReadRequest(
                connector=connector,
                environment=AssetVersionContract(
                    kind="connector_environment",
                    scope=scope,
                    object_id=env_id,
                    version=1,
                    checksum=payload_checksum(env),
                ),
                operation_key="prior-fault.sql." + uuid4().hex,
                input=DocumentReadInput(
                    document_key="file.single", document_version=1, expected_checksum="c" * 64
                ),
            ),
        )
        request = CapturePriorFaultRequestV1.model_validate(
            {
                "scope": scope.model_dump(mode="json"),
                "dataset": {
                    "dataset_id": str(p["dataset"]),
                    "version": 1,
                    "checksum": payload_checksum(dataset),
                },
                "case_id": case_id,
                "probe": probe.model_dump(mode="json"),
            }
        )
        created = datetime.now(UTC)
        identity = prior_fault_observation_identity(ctx.ids["tenant"], probe.read.operation_key)
        intent = PriorFaultIntentV1(
            id=identity,
            tenant_id=ctx.ids["tenant"],
            actor_id=ctx.ids["owner"],
            request=request,
            request_checksum=payload_checksum(request.model_dump(mode="json")),
            producer_checksum="b" * 64,
            created_at=created,
        )
        failure = PriorFaultDocumentFailureV1(
            profile="gridcrew.synthetic-document-fault.v1",
            request_key=probe.read.operation_key,
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=probe.read.input.document_key,
            document_version=1,
            checksum="c" * 64,
            status=503,
            error="synthetic_document_unavailable",
            data_time=created + timedelta(seconds=1),
        )
        raw = failure.model_dump_json().encode()
        observation = PriorFaultObservationV1(
            id=identity,
            tenant_id=ctx.ids["tenant"],
            actor_principal_id=ctx.ids["owner"],
            scope=scope,
            operation_key=probe.read.operation_key,
            request=probe,
            request_checksum=payload_checksum(probe.model_dump(mode="json")),
            tool_implementation_digest=tb.implementation_digest,
            connector_implementation_digest=cb.implementation_digest,
            target_checksum=target.checksum,
            started_at=created + timedelta(seconds=1),
            completed_at=created + timedelta(seconds=2),
            outcome="http_response",
            http_status=503,
            response_sha256=hashlib.sha256(raw).hexdigest(),
            response_bytes=len(raw),
            response_media_type="application/json",
            response_complete=True,
            authorization_rechecked=True,
            unknown_reason=None,
            fault_response=failure,
        )
        archive = await artifact_metadata(c, ctx, {"checksum": "d" * 64, "size_bytes": 1024})
        goal = await artifact_metadata(c, ctx, {"checksum": "e" * 64, "size_bytes": 128})
        evidence = uuid4()
        await c.execute(
            text(
                "INSERT INTO evidence (id,tenant_id,organization_id,workspace_id,"
                "source_kind,source,"
                "request_id,checksum,verification_status,verification_details,schema_version,actor_id,"
                "correlation_id,trace_id) VALUES "
                "(:evidence,:tenant,:organization,:workspace,'user_upload',"
                "'urn:gridcrew:synthetic:sql-metadata-only',:operation,:sha,'verified','{}'::jsonb,1,"
                ":owner,'prior-fault-sql',:trace)"
            ),
            {
                **ctx.ids,
                "evidence": evidence,
                "operation": probe.read.operation_key,
                "sha": archive[2],
                "trace": "a" * 32,
            },
        )
        record = PriorFaultRecordV1(
            intent=intent,
            observation=observation,
            archive=PayloadReference(
                artifact_id=archive[0], artifact_version=archive[1], checksum=archive[2]
            ),
            upload_evidence_id=evidence,
            archive_size_bytes=1024,
            recorded_at=created + timedelta(seconds=3),
        )
        yield (
            c,
            {
                **p,
                "id": identity,
                "intent": intent.model_dump(mode="json"),
                "record": record.model_dump(mode="json"),
                "goal": goal,
            },
        )


async def insert_intent(
    c: AsyncConnection, p: dict[str, Any], body: dict[str, Any] | None = None, **changes: Any
) -> None:
    i = p["intent"] if body is None else body
    await c.execute(
        text(
            "INSERT INTO prior_fault_intents "
            "(id,tenant_id,actor_id,dataset_id,dataset_version,case_id,"
            "operation_key,request_checksum,created_at,snapshot) VALUES "
            "(:id,:tenant,:owner,:dataset,1,"
            ":case,:operation,:sha,:created,CAST(:body AS jsonb))"
        ),
        {
            **p,
            "case": i["request"]["case_id"],
            "operation": i["request"]["probe"]["read"]["operation_key"],
            "sha": i["request_checksum"],
            "created": datetime.fromisoformat(i["created_at"]),
            "body": json.dumps(i),
            **changes,
        },
    )


async def insert_receipt(
    c: AsyncConnection, p: dict[str, Any], body: dict[str, Any] | None = None, **changes: Any
) -> None:
    r = p["record"] if body is None else body
    await c.execute(
        text(
            "INSERT INTO prior_fault_receipts "
            "(id,tenant_id,artifact_id,artifact_version,evidence_id,"
            "record_checksum,snapshot) VALUES "
            "(:id,:tenant,:artifact,:version,:evidence,:sha,CAST(:body AS jsonb))"
        ),
        {
            **p,
            "artifact": UUID(r["archive"]["artifact_id"]),
            "version": r["archive"]["artifact_version"],
            "evidence": UUID(r["upload_evidence_id"]),
            "sha": payload_checksum(r),
            "body": json.dumps(r),
            **changes,
        },
    )


async def insert_case(c: AsyncConnection, p: dict[str, Any], **changes: Any) -> None:
    await c.execute(
        text(
            "INSERT INTO prior_fault_case_inputs "
            "(tenant_id,dataset_id,dataset_version,case_id,dataset_checksum,"
            "goal_artifact_id,goal_artifact_version,goal_checksum,observation_id,record_checksum) "
            "VALUES "
            "(:tenant,:dataset,:version,:case,:dataset_sha,:goal,:goal_version,:goal_sha,:id,:record_sha)"
        ),
        {
            **p,
            "version": 1,
            "case": p["intent"]["request"]["case_id"],
            "dataset_sha": p["intent"]["request"]["dataset"]["checksum"],
            "goal": p["goal"][0],
            "goal_version": p["goal"][1],
            "goal_sha": p["goal"][2],
            "record_sha": payload_checksum(p["record"]),
            **changes,
        },
    )


async def test_real_public_metadata_positive_reaches_receipt_and_case(context: Context) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        await insert_case(c, p)
        assert (
            await c.scalar(text("SELECT snapshot FROM prior_fault_receipts WHERE id=:id"), p)
            == p["record"]
        )
        assert (
            await c.scalar(
                text("SELECT observation_id FROM prior_fault_case_inputs WHERE observation_id=:id"),
                p,
            )
            == p["id"]
        )


@pytest.mark.parametrize(
    "damage",
    [
        "tenant",
        "scope",
        "case",
        "dataset_pin",
        "tool_pin",
        "environment_pin",
        "connector_pin",
        "missing_producer",
        "null_producer",
    ],
)
async def test_intent_rejects_changed_governed_input(context: Context, damage: str) -> None:
    async with record_scope(context) as (c, p):
        i = deepcopy(p["intent"])
        changes: dict[str, Any] = {}
        if damage == "tenant":
            changes["tenant"] = context.other["tenant"]
        elif damage == "scope":
            i["request"]["scope"]["workspace_id"] = str(context.scopes[3])
        elif damage == "case":
            changes["case"] = "file_verify-N01"
        elif damage == "dataset_pin":
            i["request"]["dataset"]["checksum"] = "f" * 64
        elif damage.endswith("_pin"):
            name = damage.removesuffix("_pin")
            ref = (
                i["request"]["probe"]["tool"]
                if name == "tool"
                else i["request"]["probe"]["read"][name]
            )
            ref["checksum"] = "f" * 64
        elif damage == "missing_producer":
            i.pop("producer_checksum")
        else:
            i["producer_checksum"] = None
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_intent(c, p, i, **changes)
        await insert_intent(c, p)


@pytest.mark.parametrize(
    "damage",
    [
        "tenant",
        "scope",
        "artifact_pin",
        "artifact_version",
        "archive_size",
        "evidence_pin",
        "actor",
        "request",
    ],
)
async def test_receipt_rejects_changed_archive_or_identity(context: Context, damage: str) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        r = deepcopy(p["record"])
        changes: dict[str, Any] = {}
        if damage == "tenant":
            changes["tenant"] = context.other["tenant"]
        elif damage == "scope":
            r["observation"]["scope"]["workspace_id"] = str(context.scopes[3])
        elif damage == "artifact_pin":
            r["archive"]["checksum"] = "f" * 64
        elif damage == "artifact_version":
            r["archive"]["artifact_version"] = 2
        elif damage == "archive_size":
            r["archive_size_bytes"] += 1
        elif damage == "evidence_pin":
            r["upload_evidence_id"] = str(uuid4())
        elif damage == "actor":
            r["observation"]["actor_principal_id"] = str(uuid4())
        else:
            r["observation"]["request"]["read"]["input"]["document_version"] = 2
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_receipt(c, p, r, **changes)
        await insert_receipt(c, p)


@pytest.mark.parametrize(
    "damage",
    [
        "tenant",
        "case",
        "dataset_pin",
        "dataset_version",
        "goal_pin",
        "goal_version",
        "record_pin",
        "observation_pin",
    ],
)
async def test_case_rejects_changed_exact_input_pins(context: Context, damage: str) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        changes_by_damage: dict[str, dict[str, Any]] = {
            "tenant": {"tenant": context.other["tenant"]},
            "case": {"case": "source_cite-S05"},
            "dataset_pin": {"dataset_sha": "f" * 64},
            "dataset_version": {"version": 2},
            "goal_pin": {"goal_sha": "f" * 64},
            "goal_version": {"goal_version": 2},
            "record_pin": {"record_sha": "f" * 64},
            "observation_pin": {"id": uuid4()},
        }
        changes = changes_by_damage[damage]
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_case(c, p, **changes)
        await insert_case(c, p)


@pytest.mark.parametrize(
    "damage",
    [
        "timeout",
        "inconsistent_unknown",
        "missing_unknown",
        "status",
        "attempts",
        "retries",
        "incomplete",
        "not_rechecked",
        "missing_fault",
        "null_fault",
    ],
)
async def test_unknown_or_incomplete_observation_is_retained_but_cannot_bind(
    context: Context, damage: str
) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        r = deepcopy(p["record"])
        o = r["observation"]
        if damage == "timeout":
            o.update(
                outcome="unknown",
                unknown_reason="timeout",
                http_status=None,
                response_complete=False,
                response_bytes=0,
                response_sha256=hashlib.sha256(b"").hexdigest(),
                fault_response=None,
            )
        elif damage == "inconsistent_unknown":
            o["unknown_reason"] = "timeout"
        elif damage == "missing_unknown":
            o.pop("unknown_reason")
        elif damage == "status":
            o["http_status"] = 200
        elif damage in ("attempts", "retries"):
            o[damage] = 2
        elif damage == "incomplete":
            o["response_complete"] = False
        elif damage == "not_rechecked":
            o["authorization_rechecked"] = False
        elif damage == "missing_fault":
            o.pop("fault_response")
        else:
            o["fault_response"] = None
        # The receipt stores a failed capture, not execution eligibility. Deliberately
        # bypass Python validation for malformed SQL probes: the database must deny bind.
        await insert_receipt(c, p, r)
        p["record"] = r
        with pytest.raises(DBAPIError, match="immutable input receipt"):
            async with c.begin_nested():
                await insert_case(c, p)


@pytest.mark.parametrize(
    "table", ["prior_fault_intents", "prior_fault_receipts", "prior_fault_case_inputs"]
)
@pytest.mark.parametrize("verb", ["UPDATE", "DELETE"])
async def test_prior_fault_history_is_immutable(context: Context, table: str, verb: str) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        await insert_case(c, p)
        statement = (
            f"UPDATE {table} SET tenant_id=tenant_id WHERE tenant_id=:tenant"  # noqa: S608
            if verb == "UPDATE"
            else f"DELETE FROM {table} WHERE tenant_id=:tenant"  # noqa: S608
        )
        with pytest.raises(DBAPIError, match="immutable"):
            async with c.begin_nested():
                await c.execute(text(statement), p)


async def test_nonempty_prior_fault_history_blocks_downgrade_before_any_drop(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts: list[str] = []
    helper = import_module("migrations.versions.0026_m3_source_read_receipts")
    monkeypatch.setattr(helper, "_execute", scripts.append)
    import_module("migrations.versions.0090_m3_prior_fault_records").downgrade()
    assert len(scripts) == 1
    guard, drop = scripts[0].split("DROP TABLE", 1)
    assert (
        "prior_fault_intents" in guard
        and "prior_fault_receipts" in guard
        and "prior_fault_case_inputs" in guard
    )
    assert "prior_fault_case_inputs,prior_fault_receipts,prior_fault_intents" in drop
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        with pytest.raises(DBAPIError, match="prior fault history prevents downgrade"):
            async with c.begin_nested():
                await c.execute(text(guard))
        # Only the real pre-drop guard runs; this test never executes DROP.
        assert await c.scalar(text("SELECT id FROM prior_fault_intents WHERE id=:id"), p) == p["id"]


@pytest.mark.parametrize("damage", ["workspace", "tenant", "media", "storage", "scan", "disabled"])
async def test_receipt_checks_real_archive_metadata_not_only_json_labels(
    context: Context, damage: str
) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        archive = await artifact_metadata(
            c, context, {"checksum": "d" * 64, "size_bytes": 1024}, damage=damage
        )
        r = deepcopy(p["record"])
        r["archive"]["artifact_id"] = str(archive[0])
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_receipt(c, p, r)
        await insert_receipt(c, p)


@pytest.mark.parametrize("damage", ["workspace", "checksum", "actor", "verification"])
async def test_receipt_checks_real_evidence_scope_actor_hash_and_verification(
    context: Context, damage: str
) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        evidence = uuid4()
        values = {**context.ids, "evidence": evidence, "sha": "d" * 64, "status": "verified"}
        if damage == "workspace":
            values["workspace"] = context.scopes[3]
        elif damage == "checksum":
            values["sha"] = "f" * 64
        elif damage == "actor":
            values["owner"] = context.ids["system"]
        else:
            values["status"] = "unverified"
        await c.execute(
            text(
                "INSERT INTO evidence (id,tenant_id,organization_id,workspace_id,"
                "source_kind,source,"
                "checksum,verification_status,verification_details,schema_version,actor_id,"
                "correlation_id,trace_id) VALUES (:evidence,:tenant,:organization,:workspace,"
                "'user_upload','urn:gridcrew:synthetic:sql-metadata-only',:sha,:status,'{}'::jsonb,"
                "1,:owner,'prior-fault-sql',:trace)"
            ),
            {**values, "trace": "a" * 32},
        )
        r = deepcopy(p["record"])
        r["upload_evidence_id"] = str(evidence)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_receipt(c, p, r)
        await insert_receipt(c, p)


@pytest.mark.parametrize("damage", ["workspace", "media", "storage", "scan", "disabled"])
async def test_case_checks_real_goal_metadata(context: Context, damage: str) -> None:
    async with record_scope(context) as (c, p):
        await insert_intent(c, p)
        await insert_receipt(c, p)
        goal = await artifact_metadata(
            c, context, {"checksum": "e" * 64, "size_bytes": 128}, damage=damage
        )
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await insert_case(c, p, goal=goal[0])
        await insert_case(c, p)
