"""Native suite guards; statement-level fixtures do not prove a complete evaluation."""

import json
from datetime import UTC, datetime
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

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


async def test_suite_cannot_register_client_claimed_pass_without_exact_rules(
    context: Context,
) -> None:
    ctx, identity = context, uuid4()
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO evaluation_suites (id,tenant_id,organization_id,workspace_id,"
                        "owner_principal_id,business_key,name,status,current_version) VALUES "
                        "(:id,:tenant,:org,:workspace,:owner,:key,'SQL suite','active',1)"
                    ),
                    {
                        "id": identity,
                        "tenant": ctx.ids["tenant"],
                        "org": ctx.ids["organization"],
                        "workspace": ctx.ids["workspace"],
                        "owner": ctx.ids["owner"],
                        "key": "sql-suite-" + identity.hex,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO suite_versions (tenant_id,suite_id,version,dataset_id,"
                        "dataset_version,model_policy_id,model_policy_version,autonomy_policy_id,"
                        "autonomy_policy_version,snapshot,checksum,created_by,created_at) VALUES "
                        "(:tenant,:id,1,:dataset,1,:model,1,:autonomy,1,"
                        "CAST(:body AS jsonb),:sha,:owner,now())"
                    ),
                    {
                        "tenant": ctx.ids["tenant"],
                        "id": identity,
                        "dataset": uuid4(),
                        "model": uuid4(),
                        "autonomy": uuid4(),
                        "sha": "a" * 64,
                        "owner": ctx.ids["owner"],
                        "body": json.dumps({"passed": True}),
                    },
                )
        await transaction.rollback()


@pytest.mark.parametrize(
    "usage_based,change,accepted",
    [
        (False, None, True),
        (True, None, True),
        (False, "checksum", False),
        (True, "checksum", False),
        (False, "other_checksum", False),
        (True, "other_checksum", False),
        (False, "other_policy", False),
        (True, "other_policy", False),
        (True, "missing_profile", False),
        (True, "case_count", False),
        (True, "previous_usage_code", True),
        (False, "previous_usage_code", False),
    ],
)
async def test_suite_statement_guard_pins_each_scoring_profile_to_its_code_and_model(
    policy_context: Context, usage_based: bool, change: str | None, accepted: bool
) -> None:
    ctx = policy_context
    refs = {}
    model_uses_usage = not usage_based if change == "other_policy" else usage_based
    for family, definition in (
        (
            "model-policies",
            ModelPolicyDefinition(
                name="SQL suite model",
                input_verification="observed_usage_reference_v2"
                if model_uses_usage
                else "complete_chat_count_v1",
            ),
        ),
        ("autonomy-policies", AutonomyPolicyDefinition(name="SQL suite autonomy")),
    ):
        parent = await ctx.create(family)
        response = await ctx.client.post(
            f"/api/v1/{family}/{parent['id']}/versions",
            json={
                "expected_current_version": 0,
                "definition": definition.model_dump(mode="json"),
                "reason": "native rule-pair regression",
            },
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        version = response.json()
        refs[definition.kind] = AssetVersionContract(
            kind=definition.kind,
            object_id=UUID(str(parent["id"])),
            version=1,
            checksum=version["checksum"],
            scope=version["snapshot"]["scope"],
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
    model = ModelPolicyDefinition(
        name="SQL suite model",
        input_verification="observed_usage_reference_v2"
        if model_uses_usage
        else "complete_chat_count_v1",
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
            model_policy=refs["model_policy"],
            autonomy_policy=refs["autonomy_policy"],
            environments=(
                AssetVersionContract(
                    kind="connector_environment",
                    object_id=uuid4(),
                    version=1,
                    checksum="a" * 64,
                    scope=refs["model_policy"].scope,
                ),
            ),
        ),
        model_settings=model,
        autonomy_settings=AutonomyPolicyDefinition(name="SQL suite autonomy"),
        rules=evaluation_rules(usage_based=usage_based),
    ).model_dump(mode="json")
    if change == "checksum":
        snapshot["rules"]["scoring_code_checksum"] = "f" * 64
    elif change == "other_checksum":
        snapshot["rules"]["scoring_code_checksum"] = evaluation_rules(
            usage_based=not usage_based
        ).scoring_code_checksum
    elif change == "missing_profile":
        snapshot["rules"].pop("profile")
    elif change == "case_count":
        snapshot["rules"]["case_count"] = 59
    elif change == "previous_usage_code":
        snapshot["rules"]["scoring_code_checksum"] = (
            "d02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d"
        )
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        params = {
            "tenant": ctx.ids["tenant"],
            "org": ctx.ids["organization"],
            "workspace": ctx.ids["workspace"],
            "owner": ctx.ids["owner"],
            "dataset": dataset_id,
            "dataset_key": str(dataset_id),
            "suite": suite_id,
            "suite_key": str(suite_id),
            "model": refs["model_policy"].object_id,
            "autonomy": refs["autonomy_policy"].object_id,
            "dataset_body": json.dumps(dataset.model_dump(mode="json")),
            "dataset_sha": payload_checksum(dataset.model_dump(mode="json")),
            "suite_body": json.dumps(snapshot),
            "suite_sha": payload_checksum(snapshot),
        }
        # Deliberately narrow statement-level proof: source rows and the deferred
        # completeness guards are not claimed here. This whole fixture rolls back.
        await connection.execute(
            text(
                "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,workspace_id,"
                "owner_principal_id,business_key,name,status,current_version) VALUES "
                "(:dataset,:tenant,:org,:workspace,:owner,:dataset_key,'SQL source seam',"
                "'active',1)"
            ),
            params,
        )
        await connection.execute(
            text(
                "INSERT INTO dataset_versions (tenant_id,dataset_id,version,snapshot,checksum,"
                "created_by,created_at) VALUES (:tenant,:dataset,1,CAST(:dataset_body AS jsonb),"
                ":dataset_sha,:owner,now())"
            ),
            params,
        )
        await connection.execute(
            text(
                "INSERT INTO evaluation_suites (id,tenant_id,organization_id,workspace_id,"
                "owner_principal_id,business_key,name,status,current_version) VALUES "
                "(:suite,:tenant,:org,:workspace,:owner,:suite_key,"
                "'SQL rule pair','active',1)"
            ),
            params,
        )

        async def insert_suite() -> None:
            await connection.execute(
                text(
                    "INSERT INTO suite_versions (tenant_id,suite_id,version,dataset_id,"
                    "dataset_version,model_policy_id,model_policy_version,autonomy_policy_id,"
                    "autonomy_policy_version,snapshot,checksum,created_by,created_at) VALUES "
                    "(:tenant,:suite,1,:dataset,1,:model,1,:autonomy,1,"
                    "CAST(:suite_body AS jsonb),:suite_sha,:owner,now())"
                ),
                params,
            )

        if accepted:
            await insert_suite()
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM suite_versions WHERE suite_id=:suite"), params
                )
                == 1
            )
        else:
            with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
                async with connection.begin_nested():
                    await insert_suite()
        await transaction.rollback()
