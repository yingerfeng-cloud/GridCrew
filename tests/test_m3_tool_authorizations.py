"""Software-only proofs of the production final document Tool admission boundary."""

from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.historical_tool_authorization import (
    original_document_tool_authorization_violations,
)
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import AuditEvent, Evidence, OutboxEvent
from gridcrew_persistence.tool_authorizations import tool_authorization_identity

from tests.fixtures.m3_tool_authorizations import tool_authorization_fixture


@pytest.mark.parametrize("nested", [False, True])
async def test_actual_final_authorization_captures_replayable_source_and_single_use(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    f = await tool_authorization_fixture(monkeypatch, nested=nested)
    doc = f.document
    assert doc.dispatch_checksum == payload_checksum(f.dispatch.document.model_dump(mode="json"))
    assert f.evidence.id == tool_authorization_identity(doc.dispatch_id)
    assert f.evidence.actor_id == f.f.f.f.collector.principal_id
    assert f.envelope.task_owner_principal_id == f.f.f.f.task.owner_principal_id
    assert f.envelope.requester_principal_id == f.f.f.f.task.requester_principal_id
    assert (
        original_document_tool_authorization_violations(f.envelope, f.dispatch.document, f.request)
        == ()
    )
    assert f.f.f.rows[AuditEvent] and f.f.f.rows[OutboxEvent]
    with pytest.raises(IdempotencyConflict):
        await f.authority.authorize_send(f.dispatch)


async def test_preflight_is_not_send_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    await f.authority.validate(f.dispatch)
    assert not f.f.f.rows.get(Evidence) and not any(
        "/tool-authorizations/" in key for key in f.f.f.f.blobs.data
    )


@pytest.mark.parametrize("missing", ["writer", "protocol"])
async def test_legacy_or_unconfigured_dispatch_cannot_be_retroactively_admitted(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    if missing == "writer":
        f.authority._authorizations = None
    else:
        f.dispatch = replace(
            f.dispatch,
            document=f.dispatch.document.model_copy(update={"send_authorization_protocol": None}),
        )
        old = f.dispatch.document.model_dump(mode="json")
        assert "send_authorization_protocol" not in old
        assert DocumentToolDispatchDocument.model_validate(old) == f.dispatch.document
    with pytest.raises(InvalidMutation):
        await f.authority.authorize_send(f.dispatch)
    assert not f.f.f.rows.get(Evidence) and not any(
        "/tool-authorizations/" in key for key in f.f.f.f.blobs.data
    )


@pytest.mark.parametrize("change", ["owner_token", "collector", "actor", "native"])
async def test_pre_storage_authority_failures_do_not_emit_evidence(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    if change == "owner_token":
        f.dispatch = replace(f.dispatch, owner_token=uuid4())
    elif change == "collector":
        f.f.f.f.grants = ()
    elif change == "actor":
        f.f.f.f.original_grants = ()
    else:
        f.f.f.native_number = 2
    with pytest.raises((AuthorizationDenied, IdempotencyConflict, InvalidMutation)):
        await f.authority.authorize_send(f.dispatch)
    assert not f.f.f.rows.get(Evidence) and not any(
        "/tool-authorizations/" in key for key in f.f.f.f.blobs.data
    )


async def test_corrupt_private_write_is_not_committed(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    f.f.f.f.blobs.corrupt = True
    with pytest.raises(InvalidMutation):
        await f.authority.authorize_send(f.dispatch)
    assert not f.f.f.rows.get(Evidence)


@pytest.mark.parametrize("change", ["collector", "actor", "native", "owner", "requester"])
async def test_private_storage_suspension_does_not_extend_authority(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    blobs = f.f.f.f.blobs
    original = blobs.put_bytes

    def changed(key: str, payload: bytes, *, media_type: str, checksum: str | None = None) -> None:
        original(key, payload, media_type=media_type, checksum=checksum)
        if change == "collector":
            f.f.f.f.grants = ()
        elif change == "actor":
            f.f.f.f.original_grants = ()
        elif change == "native":
            f.f.f.native_number = 2
        elif change == "owner":
            f.f.f.f.task.owner_principal_id = uuid4()
        else:
            f.f.f.f.task.requester_principal_id = uuid4()

    monkeypatch.setattr(blobs, "put_bytes", changed)
    with pytest.raises((AuthorizationDenied, IdempotencyConflict, InvalidMutation)):
        await f.authority.authorize_send(f.dispatch)
    assert not f.f.f.rows.get(Evidence)


@pytest.mark.parametrize("failed", [Evidence, AuditEvent, OutboxEvent])
async def test_failed_admission_transaction_rolls_back_sidecar(
    monkeypatch: pytest.MonkeyPatch, failed: type[object]
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    before = {kind: len(rows) for kind, rows in f.f.f.rows.items()}
    f.f.f.fail_on = failed
    with pytest.raises(RuntimeError, match=r"synthetic.transaction.failure"):
        await f.authority.authorize_send(f.dispatch)
    assert {kind: len(rows) for kind, rows in f.f.f.rows.items()} == before


async def test_last_source_read_cannot_keep_revoked_collector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    writer = f.authority._authorizations
    assert writer is not None
    original = writer.sources
    calls = 0

    async def changed(*args: Any) -> Any:
        nonlocal calls
        result = await original(*args)
        calls += 1
        if calls == 2:
            f.f.f.f.grants = ()
        return result

    monkeypatch.setattr(writer, "sources", changed)
    with pytest.raises(AuthorizationDenied):
        await f.authority.authorize_send(f.dispatch)
    assert calls == 2 and not f.f.f.rows.get(Evidence)


@pytest.mark.parametrize("change", ["owner", "requester", "workspace", "release", "native"])
async def test_last_collector_read_cannot_hide_changed_task(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    writer = f.authority._authorizations
    assert writer is not None
    original = writer.sources
    calls = 0

    async def changed(*args: Any) -> Any:
        nonlocal calls
        result = await original(*args)
        calls += 1
        if calls == 2 and change == "native":
            f.f.f.native_number = 2
        elif calls == 2:
            field = {
                "owner": "owner_principal_id",
                "requester": "requester_principal_id",
                "workspace": "workspace_id",
                "release": "employee_release_id",
            }[change]
            setattr(f.f.f.f.task, field, uuid4())
        return result

    monkeypatch.setattr(writer, "sources", changed)
    with pytest.raises((AuthorizationDenied, IdempotencyConflict, InvalidMutation)):
        await f.authority.authorize_send(f.dispatch)
    assert calls == 2 and not f.f.f.rows.get(Evidence)


async def test_sources_and_collector_explicitly_refresh_sql_identity_map(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from gridcrew_application.authorization_capture import capture_authorizations
    from gridcrew_persistence.models import EmployeeRelease, Task
    from sqlalchemy.ext.asyncio import AsyncSession

    f = await tool_authorization_fixture(monkeypatch, authorize=False)
    writer = f.authority._authorizations
    assert writer is not None
    original = f.f.f.scalar
    refreshed = []

    async def checked(query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in (Task, EmployeeRelease):
            assert query.get_execution_options().get("populate_existing") is True
            refreshed.append(model)
        return await original(query)

    monkeypatch.setattr(f.f.f, "scalar", checked)
    session = cast(AsyncSession, f.f.f)
    with capture_authorizations():
        await writer.sources(session, f.dispatch, f.f.checks)
    await writer.collector_context(session, f.dispatch)
    assert refreshed == [Task, EmployeeRelease, Task]


@pytest.mark.parametrize("nested", [False, True])
async def test_sources_read_the_selected_graph_without_recursive_public_lookups(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    from typing import cast

    from gridcrew_application.registry import RegistryService, RegistryStore
    from gridcrew_application.registry_resolution import DeploymentCatalog
    from sqlalchemy.ext.asyncio import AsyncSession

    from packages.py.application.tests.test_registry_graph_reads import CountingStore

    f = await tool_authorization_fixture(monkeypatch, nested=nested, authorize=False)
    writer = f.authority._authorizations
    assert writer is not None
    base = f.f.f.f
    store = CountingStore(tuple(base.d.records.values()), base.original_actor.principal_id)
    registry = RegistryService(
        base.authorization, cast(RegistryStore, store), DeploymentCatalog(())
    )
    monkeypatch.setattr(f.f.checks, "_registry", registry)

    async def unexpected(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a source capture must not recursively reload each dependency")

    monkeypatch.setattr(registry, "get_object", unexpected)
    monkeypatch.setattr(registry, "get_version", unexpected)
    sources = await writer.sources(cast(AsyncSession, f.f.f), f.dispatch, f.f.checks)
    kinds = {resource.reference.kind for resource in sources.resources}
    assert {"tool", "connector", "connector_environment"} <= kinds
    assert ("skill" in kinds) is nested
    assert store.calls["get_versions"] == 1 and store.calls["get_objects"] == 2
    assert not f.f.f.rows.get(Evidence)


async def test_source_graph_revocation_during_version_io_blocks_send_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import cast

    from gridcrew_application.registry import RegistryService, RegistryStore
    from gridcrew_application.registry_resolution import DeploymentCatalog
    from sqlalchemy.ext.asyncio import AsyncSession

    from packages.py.application.tests.test_registry_graph_reads import CountingStore

    f = await tool_authorization_fixture(monkeypatch, nested=True, authorize=False)
    writer = f.authority._authorizations
    assert writer is not None
    base = f.f.f.f
    store = CountingStore(tuple(base.d.records.values()), base.original_actor.principal_id)
    registry = RegistryService(
        base.authorization, cast(RegistryStore, store), DeploymentCatalog(())
    )
    monkeypatch.setattr(f.f.checks, "_registry", registry)

    def revoked() -> None:
        base.original_grants = ()

    store.during_versions = revoked
    with pytest.raises(AuthorizationDenied):
        await writer.sources(cast(AsyncSession, f.f.f), f.dispatch, f.f.checks)
    assert not f.f.f.rows.get(Evidence)


@pytest.mark.parametrize("failure", ["unavailable", "oversized", "missing"])
async def test_tool_capture_retains_checks_and_rejects_unusable_envelopes(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from gridcrew_application.authorization_capture import AuthorizationCapture
    from gridcrew_persistence.tool_authorizations import tool_authorization_capture_envelope

    f = await tool_authorization_fixture(monkeypatch)
    iam = f.envelope.iam
    capture = AuthorizationCapture(snapshots=dict(iam.snapshots), checks=list(iam.checks))
    if failure == "unavailable":
        capture.unavailable = True
    elif failure == "oversized":
        while len(capture.checks) < 2048:
            capture.checks.extend(iam.checks[: 2048 - len(capture.checks)])
    else:
        capture.snapshots.clear()
    with pytest.raises(InvalidMutation):
        tool_authorization_capture_envelope(capture)


@pytest.mark.parametrize("revoke", [False, True])
async def test_gateway_uses_final_admission_after_credentials_and_preserves_unknown(
    monkeypatch: pytest.MonkeyPatch, revoke: bool
) -> None:
    from gridcrew_application.task_document_tools import DocumentToolDispatchPending
    from gridcrew_tool_gateway.document_connector import ConnectorReadError, ConnectorReadPermit
    from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway

    from tests.fixtures.m3_document_calls import document_call_fixture

    f, authority, _ = await document_call_fixture(
        monkeypatch, credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
    )
    phases = []

    class Credentials:
        async def resolve(self, _: ConnectorReadPermit) -> str:
            assert not f.f.rows.get(Evidence)
            phases.append("credentials")
            if revoke:
                f.f.f.original_grants = ()
            return "synthetic-private-credential"

    async def http(*args: Any) -> Any:
        assert len(f.f.rows[Evidence]) == 1
        assert all(b"synthetic-private-credential" not in raw for raw in f.f.f.blobs.data.values())
        phases.append("http")
        raise ConnectorReadError("synthetic.response.unknown")

    monkeypatch.setattr("gridcrew_tool_gateway.task_document_gateway._read_document_http", http)
    gateway = TaskDocumentReadGateway(authority, Credentials())
    with pytest.raises(AuthorizationDenied if revoke else ConnectorReadError):
        await gateway.execute(f.f.request)
    assert phases == (["credentials"] if revoke else ["credentials", "http"])
    assert bool(f.f.rows.get(Evidence)) is not revoke
    with pytest.raises((DocumentToolDispatchPending, AuthorizationDenied)):
        await gateway.execute(f.f.request)
    assert phases == (["credentials"] if revoke else ["credentials", "http"])
