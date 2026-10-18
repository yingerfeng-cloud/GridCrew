"""Real HTTP/SQLite with production approval, preview, authority and durable send code.

SQL, identity records/native proof, Blob and earlier Skill result verification are
explicit ports. These tests do not sign PostgreSQL, full Task delivery or S4.
"""

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.document_publications import DocumentPublicationReceipt
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from gridcrew_persistence.tool_operation_budget import used_tool_operations
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.document_publications import DocumentPublicationGateway

from tests.fixtures.m3_publication_writes import PublicationWriteFixture
from tests.integration.test_m3_publication_protocol import OwnedService

pytestmark = pytest.mark.integration


@pytest.fixture
def service(tmp_path: Path) -> Iterator[OwnedService]:
    store = DocumentStore(tmp_path / "actual-governed-write", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        yield OwnedService(store, server)


async def prepared(monkeypatch: pytest.MonkeyPatch, service: OwnedService):  # type: ignore[no-untyped-def]
    f = await PublicationWriteFixture.create(monkeypatch, service.origin)
    await f.p.executor.execute(f.p.request)
    await f.approve()
    c = f.request.decision.inputs.context
    f.p.database.rows[ToolCallAttempt] = [
        SimpleNamespace(tenant_id=c.scope.tenant_id, task_id=c.owner_id)
    ]
    checked = await f.store.prepare(f.request)
    gateway = DocumentPublicationGateway(
        BoundPublicationWriteAuthority(f.store, f.request), f.p.artifacts, f.p.credentials
    )
    return f, checked, gateway


async def test_real_write_requires_preview_and_completed_approval_then_persists_both_responses(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f, checked, gateway = await prepared(monkeypatch, service)
    assert service.counts() == (0, 0)
    actual = await gateway.publish(checked.approved.subject, checked.intent)
    assert isinstance(actual.value, DocumentPublicationReceipt)
    assert actual.value.write_checksum == checked.write_checksum
    assert service.counts() == (1, 1)
    assert [r["phase"] for r in service.journal()] == ["preview", "lookup", "write"]
    assert await f.store.captured(f.request) == actual
    assert len(service.journal()) == 3
    c = f.request.decision.inputs.context
    assert await used_tool_operations(f.p.database, c.scope.tenant_id, c.owner_id) == 4
    with service.store.connect() as connection:
        body = connection.execute("SELECT content FROM publications").fetchone()[0]
    assert body == f.base.d.m.sources[1].content


async def test_real_gateway_rejects_revoked_human_before_lookup_or_write(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f, checked, gateway = await prepared(monkeypatch, service)
    f.p.iam.identities_denied.add(f.base.frame.approver_principal_id)
    with pytest.raises(AuthorizationDenied):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert [r["phase"] for r in service.journal()] == ["preview"]
    assert service.counts() == (0, 0)


async def test_real_gateway_rechecks_after_credentials_and_never_sends_on_revocation(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f, checked, gateway = await prepared(monkeypatch, service)
    f.p.credential_revoke = True
    with pytest.raises(AuthorizationDenied):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert [r["phase"] for r in service.journal()] == ["preview"]
    assert service.counts() == (0, 0)


async def test_real_gateway_budget_can_block_PUT_after_actual_absence_without_fake_success(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f, checked, gateway = await prepared(monkeypatch, service)
    # Another actual-attempt budget port consumes one remaining slot before dispatch.
    c = f.request.decision.inputs.context
    f.p.database.rows[ToolCallAttempt].append(
        SimpleNamespace(tenant_id=c.scope.tenant_id, task_id=c.owner_id)
    )
    with pytest.raises(InvalidMutation, match="budget is exhausted"):
        await gateway.publish(checked.approved.subject, checked.intent)
    assert [r["phase"] for r in service.journal()] == ["preview", "lookup"]
    assert service.counts() == (0, 0) and await f.store.captured(f.request) is None
