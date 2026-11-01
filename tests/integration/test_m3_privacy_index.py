"""Real SQL/Evidence IAM lookup; synthetic bindings are not native closure proof."""

from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ArtifactService,
    AuthorizationDenied,
    AuthorizationService,
    InvalidMutation,
)
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_privacy_runtime import RuntimePrivacyBinding
from gridcrew_persistence import SqlArtifactStore
from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.evaluation_privacy_index import INDEX_SOURCE, SqlPrivacyWindowIndex
from gridcrew_persistence.models import Evidence
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration
KIND = "evaluation_privacy_runtime_window_v1"


def binding(ctx: Context) -> RuntimePrivacyBinding:
    return RuntimePrivacyBinding(
        scope=AssetScopeContract(
            tenant_id=ctx.ids["tenant"],
            organization_id=ctx.ids["organization"],
            workspace_id=ctx.ids["workspace"],
        ),
        run_id=uuid4(),
        snapshot_checksum="1" * 64,
        source_plan_checksum="2" * 64,
        window_id=uuid4(),
    )


def row(ctx: Context, original: RuntimePrivacyBinding) -> Evidence:
    now = datetime.now(UTC)
    return Evidence(
        id=uuid4(),
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
        source_kind=KIND,
        source=INDEX_SOURCE,
        request_id=str(original.window_id),
        service_or_model_version="owned-SQL-lookup-fixture",
        checksum="3" * 64,
        data_time=now,
        created_at=now,
        verification_status="verified",
        verification_details={"binding": original.model_dump(mode="json")},
        schema_version=1,
        actor_id=ctx.ids["owner"],
        correlation_id="privacy-index-SQL",
        trace_id="a" * 32,
    )


def index(ctx: Context) -> SqlPrivacyWindowIndex:
    def not_a_closure_capability(_: object) -> Any:
        raise AssertionError("SQL lookup test must never issue a closure capability")

    return SqlPrivacyWindowIndex(
        async_sessionmaker(ctx.engine, expire_on_commit=False),
        AuthorizationService(
            SqlAuthorizationReader.from_engine(ctx.engine),
            SqlSecurityAuditWriter.from_engine(ctx.engine),
        ),
        sealed_window_verifier=not_a_closure_capability,
    )


async def test_native_index_accepts_run_binding_without_inventing_case_identity(
    context: Context,
) -> None:
    original = binding(context)
    expected = row(context, original)
    sessions = async_sessionmaker(context.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add(expected)
    actual = await index(context).select(original, KIND)
    assert actual is not None and actual.id == expected.id
    assert actual.verification_details["binding"] == original.model_dump(mode="json")
    assert (
        await index(context).select(original.model_copy(update={"window_id": uuid4()}), KIND)
        is None
    )


@pytest.mark.parametrize("part", ["tenant_id", "organization_id", "workspace_id"])
async def test_native_index_cannot_reuse_another_exact_scope(context: Context, part: str) -> None:
    original = binding(context)
    sessions = async_sessionmaker(context.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add(row(context, original))
    other = original.model_copy(update={"scope": original.scope.model_copy(update={part: uuid4()})})
    assert await index(context).select(other, KIND) is None


async def test_native_index_rejects_competing_originals_in_actual_sql(context: Context) -> None:
    original = binding(context)
    sessions = async_sessionmaker(context.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add_all([row(context, original), row(context, original)])
    with pytest.raises(InvalidMutation, match="competing immutable indexes"):
        await index(context).select(original, KIND)


async def test_actual_evidence_read_still_requires_current_reader_permission(
    context: Context,
) -> None:
    original = binding(context)
    expected = row(context, original)
    sessions = async_sessionmaker(context.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add(expected)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(context.engine),
        SqlSecurityAuditWriter.from_engine(context.engine),
    )
    # get_evidence uses no object I/O. Supplying no object-store implementation
    # makes an accidental blob request fail rather than fabricating a response.
    service = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(context.engine),
        cast(Any, None),
        environment="test",
        max_upload_bytes=262144,
    )
    with pytest.raises(AuthorizationDenied):
        await service.get_evidence(context.actors["readonly"], expected.id)
    async with context.engine.begin() as connection:
        subject, _ = await actor(
            connection,
            context.ids,
            ("evidence:read",),
            scope="workspace",
            workspace=context.ids["workspace"],
        )
    allowed = await service.get_evidence(subject, expected.id)
    assert (
        allowed.id == expected.id and allowed.verification_details == expected.verification_details
    )
    with pytest.raises(AuthorizationDenied):
        await service.get_evidence(context.actors["readonly"], expected.id)
