"""Required native checks for template sources; deferred while Docker verification is paused."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from gridcrew_application import WorkforceService
from gridcrew_application.policy import Action
from gridcrew_application.position_blueprints import PlatformPositionService
from gridcrew_persistence.position_blueprints import SqlPlatformPositionStore
from gridcrew_persistence.workforce import SqlWorkforceStore
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


@pytest.fixture
async def blueprints(drafts: Context) -> AsyncIterator[Context]:
    ctx = drafts
    runtime = ctx.app.state.runtime
    runtime.position_blueprints = PlatformPositionService(
        runtime.authorization, SqlPlatformPositionStore.from_engine(ctx.engine)
    )
    runtime.workforce = WorkforceService(
        runtime.authorization, SqlWorkforceStore.from_engine(ctx.engine)
    )
    async with ctx.engine.begin() as connection:
        await actor(
            connection,
            ctx.ids,
            (
                Action.POSITION_TEMPLATE_READ.value,
                Action.POSITION_TEMPLATE_MANAGE.value,
                Action.POSITION_MANAGE.value,
                Action.DIGITAL_EMPLOYEE_MANAGE.value,
            ),
            principal=ctx.ids["owner"],
        )
    ctx.selected = ctx.actors["draft_admin"]
    yield ctx


async def test_three_real_template_copies_have_provenance_and_prefill_real_drafts(
    blueprints: Context,
) -> None:
    ctx = blueprints
    response = await ctx.client.get("/api/v1/platform-position-templates")
    assert response.status_code == 200, response.text
    sources = response.json()["items"]
    assert {v["key"] for v in sources} == {"source_cite", "file_verify", "delivery_review"}
    for source in sources:
        key = uuid4().hex
        payload = {
            "source": {k: source[k] for k in ("key", "version", "checksum")},
            "business_key": "controlled." + key,
            "reason": "Copy platform source",
        }
        response = await ctx.client.post(
            "/api/v1/position-templates/platform-imports",
            json=payload,
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 201, response.text
        receipt = response.json()
        replay = await ctx.client.post(
            "/api/v1/position-templates/platform-imports",
            json=payload,
            headers={"Idempotency-Key": key},
        )
        assert replay.json() == receipt and replay.status_code == 201
        position = await ctx.client.post(
            "/api/v1/positions",
            json={
                "organization_id": str(ctx.ids["organization"]),
                "template_id": receipt["template_id"],
                "template_version": 1,
                "business_key": "position." + key,
                "reason": "real position",
            },
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert position.status_code == 201, position.text
        employee = await ctx.client.post(
            "/api/v1/digital-employees",
            json={
                "position_id": position.json()["id"],
                "owner_principal_id": str(ctx.ids["owner"]),
                "business_key": "employee." + key,
                "display_name": source["name"],
                "reason": "real employee",
            },
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert employee.status_code == 201, employee.text
        draft = await ctx.client.post(
            f"/api/v1/digital-employees/{employee.json()['id']}/assembly-drafts",
            json={"reason": "real draft"},
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert draft.status_code == 201, draft.text
        content = draft.json()["snapshot"]["content"]
        assert content["responsibilities"] == source["responsibilities"]
        assert content["prohibited_goals"] == source["prohibited_goals"]
        assert content["permission_policies"] == [] and content["skills"] == []
        async with ctx.engine.connect() as connection:
            assert (
                await connection.execute(
                    text("SELECT count(*) FROM role_assignments WHERE principal_id = :principal"),
                    {"principal": employee.json()["principal_id"]},
                )
            ).scalar_one() == 0


@pytest.mark.parametrize("source_version", [1, 6])
async def test_native_blueprint_guard_rejects_modified_provenance_and_permission_claim(
    blueprints: Context,
    source_version: int,
) -> None:
    ctx = blueprints
    source = next(
        row
        for row in (await ctx.client.get("/api/v1/platform-position-templates")).json()["items"]
        if row["version"] == source_version
    )
    response = await ctx.client.post(
        "/api/v1/position-templates/platform-imports",
        json={
            "source": {k: source[k] for k in ("key", "version", "checksum")},
            "business_key": uuid4().hex,
            "reason": "real guarded source",
        },
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    async with ctx.engine.begin() as connection:
        with pytest.raises(DBAPIError):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO position_template_versions (tenant_id, template_id, version, "
                        "name, responsibilities, schema_version, checksum, created_by) "
                        "SELECT tenant_id, template_id, 2, name, "
                        "jsonb_set(responsibilities, '{assembly,grants_permissions}', "
                        "'true'::jsonb), "
                        "2, checksum, created_by FROM position_template_versions "
                        "WHERE template_id = :id AND version = 1"
                    ),
                    {"id": UUID(response.json()["template_id"])},
                )
