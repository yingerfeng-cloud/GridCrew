"""Actual publication/IAM producers with explicit software SQL/blob/transport ports."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    IdempotencyConflict,
    InvalidMutation,
    PolicyGrant,
    ResourceNotFound,
    policy_checksum,
)
from gridcrew_application.artifacts import ArtifactContentRejected, ArtifactStorageUnavailable
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.publication_authorizations import PUBLICATION_AUTHORIZATION_KIND
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_SEND_OPERATION
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewDispatch
from gridcrew_persistence.models import (
    AuditEvent,
    EmployeeRelease,
    Evidence,
    OutboxEvent,
    Task,
    Workspace,
)
from gridcrew_tool_gateway import document_publications as gateway
from gridcrew_tool_gateway.document_publications import PublicationOutcomeUnknown

from tests.fixtures.m3_publication_authorizations import (
    PublicationAuthorizationFixture,
    publication_authorization_fixture,
)


def sidecars(f: PublicationAuthorizationFixture) -> list[Evidence]:
    return [
        row
        for row in f.f.database.rows.get(Evidence, [])
        if row.source_kind == PUBLICATION_AUTHORIZATION_KIND
    ]


def mutation(f: PublicationAuthorizationFixture, change: str) -> Callable[[], None]:
    p = f.f.p
    # publication_plan_fixture binds the publish step to the second actual input.
    source = p.request.opening.decision.inputs.input_references[1]

    def alter() -> None:
        if change == "actor":
            p.iam.identities_denied.add(
                p.request.opening.decision.inputs.context.actor_principal_id
            )
        elif change == "collector":
            p.iam.identities_denied.add(f.f.base.collector.principal_id)
        elif change == "native":
            p.native.denied = True
        elif change in {"owner", "requester"}:
            setattr(f.f.base.task, change + "_principal_id", uuid4())
        elif change == "workspace":
            f.f.base.task.workspace_id = uuid4()
        elif change == "artifact_scope":
            p.metadata.artifacts[source.artifact_id] = replace(
                p.metadata.artifacts[source.artifact_id], workspace_id=uuid4()
            )
        elif change == "artifact_status":
            p.metadata.artifacts[source.artifact_id] = replace(
                p.metadata.artifacts[source.artifact_id], status="archived"
            )
        elif change == "key":
            key = source.artifact_id, source.artifact_version
            old = p.metadata.versions[key]
            p.blobs.data["changed-source-key"] = p.blobs.data[old.object_key]
            p.metadata.versions[key] = replace(old, object_key="changed-source-key")
        else:
            raise AssertionError(change)

    return alter


async def test_every_physical_send_has_committed_original_authority_without_double_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    original = f.transport
    phases: list[str] = []

    async def observed(*args: Any, **kwargs: Any) -> tuple[int, bytes, Any]:
        phase = (
            "preview" if args[3].endswith("/preview") else "lookup" if args[2] == "GET" else "write"
        )
        found = [r for r in sidecars(f) if r.verification_details["physical_phase"] == phase]
        assert len(found) == 1
        assert f.f.database.locks
        phases.append(phase)
        return await original(*args, **kwargs)

    monkeypatch.setattr(gateway, "_http", observed)
    await f.authorize()
    await f.f.approved()
    await f.f.executor.execute(f.f.request)
    assert phases == ["preview", "lookup", "write"]
    assert len(sidecars(f)) == 3
    preview = f.f.base.subject_operations[f.f.p.request.operation_id]
    assert preview.attempt_count == 1
    sends = [
        r
        for r in f.f.base.subject_operations.values()
        if r.operation_type == PUBLICATION_SEND_OPERATION
    ]
    assert len(sends) == 2 and all(r.attempt_count == 1 for r in sends)
    # Actual File predecessor plus three physical publication requests retain four slots.
    from gridcrew_persistence.tool_operation_budget import used_tool_operations

    async with f.f.store.sessions() as session:
        assert await used_tool_operations(session, f.f.base.task.tenant_id, f.f.base.task.id) == 4
    await f.f.executor.execute(f.f.request)
    await f.authorize()
    assert phases == ["preview", "lookup", "write"]


@pytest.mark.parametrize("stage", ["put", "head", "readback"])
@pytest.mark.parametrize(
    "change",
    [
        "collector",
        "actor",
        "native",
        "owner",
        "requester",
        "workspace",
        "artifact_scope",
        "artifact_status",
        "key",
    ],
)
async def test_private_archive_io_cannot_extend_authority_or_replace_sources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage: str,
    change: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    alter = mutation(f, change)
    blobs = f.f.p.blobs
    old_put, old_head, old_get = blobs.put_bytes, blobs.head, blobs.get_bytes_bounded
    private_reads: list[str] = []

    def put(key: str, raw: bytes, *, media_type: str, checksum: str | None = None) -> None:
        old_put(key, raw, media_type=media_type, checksum=checksum)
        if stage == "put" and "/publication-authorizations/" in key:
            alter()

    def head(key: str) -> Any:
        value = old_head(key)
        if stage == "head" and "/publication-authorizations/" in key:
            alter()
        return value

    def get(key: str, maximum: int) -> bytes:
        value = old_get(key, maximum)
        if "/publication-authorizations/" in key:
            private_reads.append(key)
            if stage == "readback":
                alter()
        return value

    monkeypatch.setattr(blobs, "put_bytes", put)
    monkeypatch.setattr(blobs, "head", head)
    monkeypatch.setattr(blobs, "get_bytes_bounded", get)
    with pytest.raises(
        (
            AuthorizationDenied,
            InvalidMutation,
            IdempotencyConflict,
            ResourceNotFound,
            ArtifactContentRejected,
            ArtifactStorageUnavailable,
            ModelExecutionProofRejected,
        )
    ):
        await f.authorize()
    assert not f.transport.phases and not sidecars(f)
    assert f.f.base.subject_operations[f.f.p.request.operation_id].attempt_count == 0
    if change == "collector" and stage in {"put", "head"}:
        assert not private_reads


@pytest.mark.parametrize("change", ["collector", "owner", "requester", "workspace", "native"])
async def test_final_task_and_collector_checks_follow_complete_final_capture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    store = f.f.p.store
    original, alter = store._admit_dispatch, mutation(f, change)
    count = 0

    async def admit(*args: Any) -> Any:
        nonlocal count
        result = await original(*args)
        count += 1
        if count == 2:
            alter()
        return result

    monkeypatch.setattr(store, "_admit_dispatch", admit)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await f.authorize()
    assert count == 2 and not f.transport.phases and not sidecars(f)
    assert f.f.base.subject_operations[f.f.p.request.operation_id].attempt_count == 0


@pytest.mark.parametrize("failed", [Evidence, AuditEvent, OutboxEvent])
async def test_sidecar_and_dispatch_commit_atomically_before_http(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failed: type[object],
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    writer = f.f.p.store.authorizations
    assert writer is not None
    old = writer.prepare

    async def prepared(*args: Any) -> Any:
        value = await old(*args)
        f.f.database.fail_on = failed
        return value

    monkeypatch.setattr(writer, "prepare", prepared)
    with pytest.raises(RuntimeError, match=r"synthetic.preview.transaction"):
        await f.authorize()
    assert not f.transport.phases and not sidecars(f)
    operation = f.f.base.subject_operations[f.f.p.request.operation_id]
    assert operation.attempt_count == 0 and not (operation.external_receipt or {}).get("dispatch")


@pytest.mark.parametrize("fault", ["put", "head", "get", "corrupt"])
async def test_private_storage_failure_never_uses_original_request_slot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fault: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    blobs = f.f.p.blobs
    old_put, old_head, old_get = blobs.put_bytes, blobs.head, blobs.get_bytes_bounded

    def put(key: str, raw: bytes, *, media_type: str, checksum: str | None = None) -> None:
        if "/publication-authorizations/" in key and fault == "put":
            raise OSError("synthetic.private.put")
        old_put(key, raw, media_type=media_type, checksum=checksum)
        if "/publication-authorizations/" in key and fault == "corrupt":
            blobs.data[key] = raw + b"changed", media_type

    def head(key: str) -> Any:
        if "/publication-authorizations/" in key and fault == "head":
            raise OSError("synthetic.private.head")
        return old_head(key)

    def get(key: str, maximum: int) -> bytes:
        if "/publication-authorizations/" in key and fault == "get":
            raise OSError("synthetic.private.get")
        return old_get(key, maximum)

    monkeypatch.setattr(blobs, "put_bytes", put)
    monkeypatch.setattr(blobs, "head", head)
    monkeypatch.setattr(blobs, "get_bytes_bounded", get)
    with pytest.raises((OSError, InvalidMutation)):
        await f.authorize()
    assert not f.transport.phases and not sidecars(f)
    assert f.f.base.subject_operations[f.f.p.request.operation_id].attempt_count == 0


async def test_unconfigured_writer_fails_closed_and_does_not_send(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    f.f.p.store.authorizations = None
    with pytest.raises(InvalidMutation):
        await f.authorize()
    assert not sidecars(f) and not f.transport.phases


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
async def test_unknown_response_keeps_pre_send_witness_without_repeating_same_native_send(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: Literal["preview", "lookup", "write"],
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase, authorize=False)
    original = f.transport

    async def unknown(*args: Any, **kwargs: Any) -> tuple[int, bytes, Any]:
        current = (
            "preview" if args[3].endswith("/preview") else "lookup" if args[2] == "GET" else "write"
        )
        result = await original(*args, **kwargs)
        if current == phase:
            raise PublicationOutcomeUnknown("synthetic.response_lost")
        return result

    monkeypatch.setattr(gateway, "_http", unknown)
    with pytest.raises(PublicationOutcomeUnknown):
        await f.authorize()
    assert f.document.physical_phase == phase
    assert f.dispatch.send_authorization_protocol == "gridcrew.publication.send.v1"
    count = len(f.transport.phases)
    with pytest.raises((IdempotencyConflict, InvalidMutation)):
        await f.authorize()
    assert len(f.transport.phases) == count


async def test_existing_legacy_preview_dispatch_cannot_gain_witness_or_repeat_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)

    async def unknown(*args: Any, **kwargs: Any) -> tuple[int, bytes, Any]:
        await f.transport(*args, **kwargs)
        raise PublicationOutcomeUnknown("synthetic.response_lost")

    monkeypatch.setattr(gateway, "_http", unknown)
    with pytest.raises(PublicationOutcomeUnknown):
        await f.authorize()
    dispatch = f.dispatch
    assert isinstance(dispatch, TaskPublicationPreviewDispatch)
    legacy = dispatch.model_copy(update={"send_authorization_protocol": None})
    assert "send_authorization_protocol" not in legacy.model_dump(mode="json")
    operation = f.f.base.subject_operations[f.f.p.request.operation_id]
    assert operation.external_receipt is not None
    operation.external_receipt["dispatch"] = legacy.model_dump(mode="json")
    identity = f.evidence.id
    f.f.base.evidence.pop(identity)
    f.f.database.rows[Evidence] = [
        r for r in f.f.database.rows[Evidence] if r.source_kind != PUBLICATION_AUTHORIZATION_KIND
    ]
    with pytest.raises((IdempotencyConflict, InvalidMutation)):
        await f.authorize()
    assert f.transport.phases == ["preview"] and not sidecars(f)


async def test_collector_read_owner_condition_uses_actual_evidence_attributes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path)
    original = f.f.p.iam.load
    collector = f.f.base.collector

    async def load(**kwargs: Any) -> AuthorizationSnapshot:
        current = await original(**kwargs)
        if kwargs["principal_id"] != collector.principal_id:
            return current
        old = current.grants[0]
        remaining = replace(old, actions=tuple(a for a in old.actions if a != "evidence:read"))
        remaining = replace(
            remaining,
            checksum=policy_checksum(
                effect=remaining.effect, actions=remaining.actions, conditions=remaining.conditions
            ),
        )
        conditions = {"resource_owner": "actor"}
        owner = PolicyGrant(
            uuid4(),
            1,
            "allow",
            ("evidence:read",),
            conditions,
            1,
            policy_checksum(effect="allow", actions=("evidence:read",), conditions=conditions),
            old.scope_type,
        )
        return replace(current, grants=(remaining, owner))

    monkeypatch.setattr(f.f.p.iam, "load", load)
    writer = f.f.p.store.authorizations
    assert writer is not None
    async with writer.sessions() as session:
        with pytest.raises(AuthorizationDenied):
            await writer.collector_context(session, f.request, f.dispatch)


async def test_sql_security_sources_are_explicitly_refreshed_before_send(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, authorize=False)
    original = f.f.database.scalar
    checks: list[type[Any]] = []

    async def scalar(query: Any) -> Any:
        model = query.column_descriptions[0]["entity"]
        if model in {Task, EmployeeRelease, Workspace} and query.get_execution_options().get(
            "populate_existing"
        ):
            checks.append(model)
        return await original(query)

    monkeypatch.setattr(f.f.database, "scalar", scalar)
    await f.authorize()
    assert all(checks.count(model) >= 2 for model in (Task, EmployeeRelease, Workspace))


@pytest.mark.parametrize("when", ["lookup", "write"])
async def test_original_human_revocation_during_private_archive_blocks_next_physical_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    when: str,
) -> None:
    f = await publication_authorization_fixture(
        monkeypatch, tmp_path, phase="write", authorize=False
    )
    original = f.f.p.blobs.put_bytes
    count = 0

    def put(key: str, raw: bytes, *, media_type: str, checksum: str | None = None) -> None:
        nonlocal count
        original(key, raw, media_type=media_type, checksum=checksum)
        if "/publication-authorizations/" in key:
            count += 1
            if count == (1 if when == "lookup" else 2):
                f.f.p.iam.identities_denied.add(f.f.base.frame.approver_principal_id)

    monkeypatch.setattr(f.f.p.blobs, "put_bytes", put)
    with pytest.raises(AuthorizationDenied):
        await f.authorize()
    expected = ["preview"] if when == "lookup" else ["preview", "lookup"]
    assert f.transport.phases == expected
    assert [row.verification_details["physical_phase"] for row in sidecars(f)] == expected
    sends = [
        r
        for r in f.f.base.subject_operations.values()
        if r.operation_type == PUBLICATION_SEND_OPERATION
    ]
    assert len(sends) == (0 if when == "lookup" else 1)
