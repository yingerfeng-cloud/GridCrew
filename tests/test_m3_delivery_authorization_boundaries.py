"""Actual delivery acceptance and history readers with explicit software I/O ports.

The model, native History, SQL and object store are synthetic fixture ports. These
tests do not establish real evaluation runs, a live rollback, or whole-case privacy.
"""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_delivery import TASK_DELIVERY_KIND, TaskAgentDeliveryEvidence
from gridcrew_contracts.task_delivery_authorizations import (
    TASK_DELIVERY_AUTHORIZATION_KIND,
    TaskDeliveryAuthorizationDocument,
    TaskDeliveryAuthorizationEnvelope,
    task_delivery_authorization_checksum,
    task_delivery_authorization_identity,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    AuditEvent,
    Evidence,
    OutboxEvent,
    TaskDeliverable,
)
from gridcrew_temporal_workflows import DATA_CONVERTER

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.fixtures.m3_task_delivery_publication import publication_fixture


@dataclass
class PublicationBoundary:
    delivery: Any
    publisher: Any
    rows: Any
    iam: Any
    blobs: Any

    async def produce(self) -> Any:
        return await self.publisher.deliver(self.delivery.request)

    def originals(self) -> list[Any]:
        return [
            row
            for row in self.rows.rows.get(Evidence, [])
            if row.source_kind == TASK_DELIVERY_AUTHORIZATION_KIND
        ]

    def document(self) -> TaskDeliveryAuthorizationDocument:
        assert len(self.originals()) == 1
        return TaskDeliveryAuthorizationDocument.model_validate(
            self.originals()[0].verification_details
        )

    def envelope(self) -> TaskDeliveryAuthorizationEnvelope:
        return TaskDeliveryAuthorizationEnvelope.model_validate_json(
            self.blobs.data[self.document().object_key][0]
        )


async def publication_boundary(monkeypatch: pytest.MonkeyPatch) -> PublicationBoundary:
    delivery, publisher = await publication_fixture(monkeypatch)
    rows = delivery.f.f.f
    return PublicationBoundary(delivery, publisher, rows, rows.f, delivery.f.blobs)


def committed_graph(rows: Any) -> dict[str, Any]:
    """Freeze values rather than compare two references to the ORM identity map."""
    return {
        model.__name__: [
            {column.name: deepcopy(getattr(row, column.name)) for column in row.__table__.columns}
            for row in rows.rows.get(model, [])
        ]
        for model in (
            ActivityOperation,
            Evidence,
            ArtifactEvidenceLink,
            TaskDeliverable,
            AuditEvent,
            OutboxEvent,
        )
    }


def no_private_iam(value: str, document: TaskDeliveryAuthorizationDocument) -> None:
    for forbidden in (
        '"snapshots"',
        '"grants"',
        '"membership_id"',
        '"snapshot_checksum"',
        '"object_key"',
        "gridcrew.task.delivery.authorization-envelope.v1",
        document.object_key,
    ):
        assert forbidden not in value


async def test_actual_acceptance_private_iam_does_not_enter_delivery_or_event_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await publication_boundary(monkeypatch)
    event_ids = {
        id(row) for model in (AuditEvent, OutboxEvent) for row in x.rows.rows.get(model, [])
    }
    result = await x.produce()
    document, envelope = x.document(), x.envelope()
    assert x.originals()[0].id == task_delivery_authorization_identity(result.operation_id)
    assert envelope.stage == "temporal_delivery_acceptance" and envelope.iam.checks
    assert envelope.delivery.original_authorization is None
    assert envelope.delivery.output.checksum == result.output_checksum
    no_private_iam(result.model_dump_json(), document)
    version = x.delivery.f.store.versions[result.output_artifact_id, result.output_artifact_version]
    no_private_iam(x.blobs.data[version.object_key][0].decode(), document)
    operation = next(
        row for row in x.rows.rows[ActivityOperation] if row.operation_id == result.operation_id
    )
    no_private_iam(json.dumps(operation.external_receipt), document)
    events = [
        row
        for model in (AuditEvent, OutboxEvent)
        for row in x.rows.rows.get(model, [])
        if id(row) not in event_ids
    ]
    assert events
    for row in events:
        body = {column.name: getattr(row, column.name) for column in row.__table__.columns}
        no_private_iam(json.dumps(body, default=str), document)
    for payload in await DATA_CONVERTER.encode([x.delivery.request, result]):
        no_private_iam(payload.data.decode(), document)


@pytest.mark.parametrize("identity", ["executor", "collector"])
@pytest.mark.parametrize("phase", ["put", "head", "get"])
async def test_private_archive_does_not_preserve_revoked_acceptance_permission(
    monkeypatch: pytest.MonkeyPatch, identity: str, phase: str
) -> None:
    x = await publication_boundary(monkeypatch)
    before = committed_graph(x.rows)
    original = getattr(
        x.blobs, {"put": "put_bytes", "head": "head", "get": "get_bytes_bounded"}[phase]
    )
    changed = 0

    def revoke(key: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal changed
        value = original(key, *args, **kwargs)
        if "/delivery-authorizations/" in key:
            changed += 1
            if identity == "executor":
                x.iam.original_grants = ()
            else:
                x.iam.grants = ()
        return value

    monkeypatch.setattr(
        x.blobs, {"put": "put_bytes", "head": "head", "get": "get_bytes_bounded"}[phase], revoke
    )
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await x.produce()
    assert changed >= 1
    assert committed_graph(x.rows) == before
    assert not x.originals()


@pytest.mark.parametrize(
    "field", ["owner_principal_id", "version", "input_digest", "input_manifest"]
)
async def test_private_archival_cannot_accept_replaced_original_task_sources(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    x = await publication_boundary(monkeypatch)
    before = committed_graph(x.rows)
    original = x.blobs.put_bytes
    changed = 0

    def mutate(key: str, *args: Any, **kwargs: Any) -> None:
        nonlocal changed
        original(key, *args, **kwargs)
        if "/delivery-authorizations/" not in key:
            return
        changed += 1
        task = x.iam.task
        value = (
            uuid4()
            if field == "owner_principal_id"
            else task.version + 1
            if field == "version"
            else "f" * 64
            if field == "input_digest"
            else {**task.input_manifest, "employee_id": str(uuid4())}
        )
        setattr(task, field, value)
        if field == "input_manifest":
            task.input_digest = payload_checksum(task.input_manifest)

    monkeypatch.setattr(x.blobs, "put_bytes", mutate)
    with pytest.raises((AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected)):
        await x.produce()
    assert changed == 1 and committed_graph(x.rows) == before


@pytest.mark.parametrize("model", [Evidence, TaskDeliverable, AuditEvent, OutboxEvent])
async def test_original_authorization_and_delivery_acceptance_share_the_original_transaction(
    monkeypatch: pytest.MonkeyPatch, model: type[Any]
) -> None:
    x = await publication_boundary(monkeypatch)
    before = committed_graph(x.rows)
    original = x.rows.add
    failed = 0

    def fail(row: Any) -> None:
        nonlocal failed
        if type(row) is model and (
            model is not Evidence
            or row.source_kind in {TASK_DELIVERY_KIND, TASK_DELIVERY_AUTHORIZATION_KIND}
        ):
            failed += 1
            raise RuntimeError("synthetic.delivery.acceptance.transaction.failure")
        original(row)

    monkeypatch.setattr(x.rows, "add", fail)
    with pytest.raises(
        RuntimeError, match=r"synthetic\.delivery\.acceptance\.transaction\.failure"
    ):
        await x.produce()
    assert failed == 1 and committed_graph(x.rows) == before


@pytest.mark.parametrize("legacy", [False, True])
async def test_existing_terminal_delivery_never_creates_replacement_original_iam(
    monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    x = await publication_boundary(monkeypatch)
    result = await x.produce()
    if legacy:
        # A synthetic prior-format fact derived from actual accepted output; this
        # does not stand in for an original legacy native History.
        evidence = next(row for row in x.rows.rows[Evidence] if row.id == result.evidence_id)
        proof = TaskAgentDeliveryEvidence.model_validate(evidence.verification_details)
        evidence.verification_details = proof.model_copy(
            update={"original_authorization": None}
        ).model_dump(mode="json")
        evidence.checksum = payload_checksum(evidence.verification_details)
        x.rows.rows[Evidence] = [
            row
            for row in x.rows.rows[Evidence]
            if row.source_kind != TASK_DELIVERY_AUTHORIZATION_KIND
        ]
    before = committed_graph(x.rows)
    original = x.blobs.put_bytes

    def no_replacement(key: str, *args: Any, **kwargs: Any) -> None:
        assert "/delivery-authorizations/" not in key, "Terminal retry fabricated new original IAM"
        original(key, *args, **kwargs)

    monkeypatch.setattr(x.blobs, "put_bytes", no_replacement)
    assert await x.produce() == result
    assert committed_graph(x.rows) == before
    assert len(x.originals()) == (0 if legacy else 1)


def history_original(x: EvaluationDeliveryFixture) -> Evidence:
    matches = [
        row for row in x.rows[Evidence] if row.source_kind == TASK_DELIVERY_AUTHORIZATION_KIND
    ]
    assert len(matches) == 1
    return cast(Evidence, matches[0])


def remove_history_original(x: EvaluationDeliveryFixture, identity: Any) -> None:
    for rows in (x.rows, x.d.f.f.f.rows):
        rows[Evidence] = [row for row in rows[Evidence] if row.id != identity]


async def test_actual_historical_acceptance_replays_only_original_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    original = history_original(x)
    doc = TaskDeliveryAuthorizationDocument.model_validate(original.verification_details)
    # The history reader has its own AuthorizationService. Revoking both original
    # actors today must not rewrite their recorded permission at acceptance.
    x.d.f.f.f.f.grants = ()
    x.d.f.f.f.f.original_grants = ()
    result = await x.collect()
    inventory = result.original_authorizations
    assert inventory is not None and len(inventory.entries) == 1
    observed = inventory.entries[0].authorization
    assert observed is not None and observed.verification == "original_checks_replayed"
    assert observed.replayed_check_count == observed.check_count and not observed.violations
    assert observed.full_privacy_and_scope == "not_established"
    assert observed.full_source_reads == "not_established"
    assert observed.earlier_artifact_upload == "not_established"
    assert inventory.full_privacy_and_scope == "not_established"
    no_private_iam(result.model_dump_json(), doc)


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "evidence:read", "artifact:download"]
)
@pytest.mark.parametrize("phase", ["before", "after_head", "after_get"])
async def test_recorded_acceptance_allow_cannot_replace_current_history_read_permission(
    monkeypatch: pytest.MonkeyPatch, action: str, phase: str
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    assert history_original(x)
    head, get = x.blobs.head, x.blobs.get_bytes_bounded
    private_gets = 0
    if phase == "before":
        x.denied.add(action)

    def after_head(key: str) -> Any:
        value = head(key)
        if phase == "after_head" and "/delivery-authorizations/" in key:
            x.denied.add(action)
        return value

    def after_get(key: str, bound: int) -> bytes:
        nonlocal private_gets
        value = cast(bytes, get(key, bound))
        if "/delivery-authorizations/" in key:
            private_gets += 1
            if phase == "after_get":
                x.denied.add(action)
        return value

    monkeypatch.setattr(x.blobs, "head", after_head)
    monkeypatch.setattr(x.blobs, "get_bytes_bounded", after_get)
    with pytest.raises(AuthorizationDenied):
        await x.collect()
    assert private_gets == (1 if phase == "after_get" else 0)


@pytest.mark.parametrize("legacy", [False, True])
async def test_historical_missing_original_cannot_be_filled_with_current_authorization(
    monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    original = history_original(x)
    remove_history_original(x, original.id)
    if legacy:
        row = next(row for row in x.rows[Evidence] if row.id == x.result.evidence_id)
        x.proof = x.proof.model_copy(update={"original_authorization": None})
        row.verification_details = x.proof.model_dump(mode="json")
        row.checksum = payload_checksum(row.verification_details)
    get = x.blobs.get_bytes_bounded
    private_gets = 0

    def read(key: str, bound: int) -> bytes:
        nonlocal private_gets
        if "/delivery-authorizations/" in key:
            private_gets += 1
        return cast(bytes, get(key, bound))

    monkeypatch.setattr(x.blobs, "get_bytes_bounded", read)
    if legacy:
        result = await x.collect()
        inventory = result.original_authorizations
        assert inventory is not None and len(inventory.entries) == 1
        assert inventory.entries[0].authorization is None
        assert inventory.full_privacy_and_scope == "not_established"
    else:
        with pytest.raises(InvalidMutation):
            await x.collect()
    assert private_gets == 0


@pytest.mark.parametrize("wrong_task", [False, True])
async def test_complete_delivery_history_rejects_an_unreferenced_original_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    wrong_task: bool,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    orphan = deepcopy(history_original(x))
    orphan.id = uuid4()
    orphan.request_id = str(orphan.id)
    if wrong_task:
        document = TaskDeliveryAuthorizationDocument.model_validate(
            {**orphan.verification_details, "task_id": str(uuid4())}
        )
        orphan.verification_details = document.model_dump(mode="json")
        orphan.checksum = task_delivery_authorization_checksum(document)
        # Only the original operation_id now associates this new orphan identity
        # with the Task; neither expected Evidence ID nor request_id can catch it.
        assert document.operation_id == x.proof.operation_id
    for rows in (x.rows, x.d.f.f.f.rows):
        rows[Evidence].append(orphan)
    with pytest.raises(InvalidMutation):
        await x.collect()


async def test_evidence_revocation_during_last_inventory_cannot_return_historical_iam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await EvaluationDeliveryFixture.create(monkeypatch)
    assert history_original(x)
    original_query = x.scalars
    original_get = x.blobs.get_bytes_bounded
    inventory_reads = 0
    private_gets = 0

    async def query(statement: Any) -> tuple[Any, ...]:
        nonlocal inventory_reads
        value = await original_query(statement)
        params = statement.compile().params
        if (
            statement.column_descriptions[0]["entity"] is Evidence
            and params.get("verification_details_1") == "task_id"
        ):
            inventory_reads += 1
            # Initial inventory, first watched-source sweep, final watched-source
            # sweep: revoke after the last SQL read, before its returning fence.
            if inventory_reads == 3:
                x.denied.add("evidence:read")
        return value

    def get(key: str, bound: int) -> bytes:
        nonlocal private_gets
        if "/delivery-authorizations/" in key:
            private_gets += 1
        return cast(bytes, original_get(key, bound))

    monkeypatch.setattr(x, "scalars", query)
    monkeypatch.setattr(x.blobs, "get_bytes_bounded", get)
    with pytest.raises(AuthorizationDenied):
        await x.collect()
    assert inventory_reads == 3 and private_gets == 1
