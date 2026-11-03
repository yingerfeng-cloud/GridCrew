"""Actual SQL preparation reader/facts + IAM, with explicit in-memory I/O ports.

No live SQL database, provider, Docker, original Task or execution right is claimed.
The fixture emits existing receipt schemas rather than stubbing read_preparation.
"""

import asyncio
import copy
import json
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_native import NativePreparationFact
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.task_agent_inputs import TaskAgentPreparationDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import Task
from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_preparation_sources import PRIVATE_MARKER, PreparationSourcesFixture


async def test_initial_and_final_task_reads_use_the_actual_single_primary_key() -> None:
    x = PreparationSourcesFixture()
    assert tuple(column.key for column in inspect(Task).primary_key) == ("id",)
    # SQLAlchemy itself rejects the old tenant/id pair before attempting I/O.
    async with AsyncSession() as session:
        with pytest.raises(InvalidRequestError, match="Incorrect number of values"):
            await session.get(Task, (x.task.tenant_id, x.task.id))
    await x.collect()
    assert [identity for cls, identity, _ in x.sql_gets if cls is Task] == [
        x.task.id,
        x.task.id,
    ]


@pytest.mark.parametrize("stage", ["initial", "final"])
@pytest.mark.parametrize("field", ["id", "tenant_id", "organization_id", "workspace_id"])
async def test_single_primary_key_keeps_all_original_sql_scope_fences(
    stage: str, field: str
) -> None:
    x = PreparationSourcesFixture()
    count = 0

    def change(cls: type[Any], _: Any) -> None:
        nonlocal count
        if cls is Task:
            count += 1
            if count == (1 if stage == "initial" else 2):
                x.sql_task = copy.copy(x.task)
                setattr(x.sql_task, field, uuid4())

    x.on_get = change
    with pytest.raises(InvalidMutation, match=r"missing or differs|inventory changed"):
        await x.collect()


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
@pytest.mark.parametrize("snapshot", [False, True])
async def test_existing_receipt_formats_preserve_private_originals_and_legacy_absence(
    kind: str, snapshot: bool
) -> None:
    x = PreparationSourcesFixture(kind, snapshot=snapshot)
    before = copy.deepcopy(x.operations[0].external_receipt)
    value = await x.collect()
    assert len(value.preparations) == 1
    original = value.preparations[0]
    assert original.operation_id == x.operations[0].operation_id
    assert original.native_run_id == x.operations[0].first_run_id
    assert original.receipt_checksum == payload_checksum(before)
    assert original.document == x.doc
    assert bool(original.document.native_snapshot) is snapshot
    assert ("native_snapshot" in original.document.model_dump()) is snapshot
    assert x.operations[0].external_receipt == before
    assert value.native_source_checksum == native_model_source_checksum(x.native)
    assert (value.run_id, value.run_checksum, value.round_number, value.case_id, value.task_id) == (
        x.native.run_id,
        x.native.run_checksum,
        x.native.round_number,
        x.native.case_id,
        x.native.task_id,
    )
    assert x.sql_reads == 2 and x.task_reads == 3 and x.iam_reads == 6
    assert all(q.get_execution_options()["populate_existing"] for q in x.queries)
    task_gets = [kwargs for cls, _, kwargs in x.sql_gets if cls is Task]
    assert len(task_gets) == 2 and all(k["populate_existing"] for k in task_gets)
    assert "document=" not in repr(value) and PRIVATE_MARKER not in repr(value)
    if snapshot:
        # This is a private evidence DTO. Serialization contains the original and
        # must never be confused with a safe display or public qualification.
        assert PRIVATE_MARKER in value.model_dump_json()
        assert PRIVATE_MARKER not in repr(original.document.native_snapshot)
    assert value.profile == "gridcrew.evaluation.case-preparation-sources.v1"
    assert "verified" not in value.model_dump() and "permission" not in value.model_dump()


async def test_complete_inventory_includes_unreferenced_sql_operations_in_stable_order() -> None:
    x = PreparationSourcesFixture(snapshot=False)
    for _ in range(63):
        doc = x.doc.model_copy(
            update={
                "bootstrap": x.doc.bootstrap.model_copy(
                    update={"preparation_operation_id": uuid4()}
                )
            }
        )
        x.add_document(doc)
    # Only one native Activity references a row; SQL must still enumerate all 64.
    value = await x.collect()
    identities = tuple(p.operation_id for p in value.preparations)
    assert identities == tuple(sorted(r.operation_id for r in x.operations))
    assert len(identities) == 64
    assert all(q._limit_clause.value == 65 for q in x.queries)
    assert all(p.document.native_snapshot is None for p in value.preparations)


async def test_sixty_fifth_sql_operation_rejects_instead_of_accepting_truncated_inventory() -> None:
    x = PreparationSourcesFixture(snapshot=False)
    for _ in range(64):
        x.add_document(
            x.doc.model_copy(
                update={
                    "bootstrap": x.doc.bootstrap.model_copy(
                        update={"preparation_operation_id": uuid4()}
                    )
                }
            )
        )
    with pytest.raises(InvalidMutation, match="complete bound"):
        await x.collect()
    assert x.sql_reads == 1


async def test_native_reference_inventory_also_has_complete_sixty_four_limit() -> None:
    x = PreparationSourcesFixture(snapshot=False)
    run = x.native.runs[0]
    activity = run.activities[0]
    assert isinstance(activity.fact, NativePreparationFact) and activity.fact.result is not None
    facts = []
    for number in range(65):
        result = activity.fact.result.model_copy(
            update={
                "agent": x.doc.bootstrap.model_copy(update={"preparation_operation_id": uuid4()})
            }
        )
        facts.append(
            activity.model_copy(
                update={
                    "scheduled_event_id": number + 1,
                    "activity_id": f"synthetic-preparation-{number}",
                    "fact": activity.fact.model_copy(update={"result": result}),
                }
            )
        )
    x.native = x.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": tuple(facts), "event_count": 66}),)}
    )
    with pytest.raises(InvalidMutation, match="native operation inventory"):
        await x.collect()
    assert x.sql_reads == 0


async def test_duplicate_sql_identity_is_never_accepted_as_complete() -> None:
    x = PreparationSourcesFixture()
    x.operations.append(copy.copy(x.operations[0]))
    with pytest.raises(InvalidMutation, match="complete bound"):
        await x.collect()


async def test_sql_scope_and_kind_predicates_do_not_import_neighbor_tasks_or_other_operations() -> (
    None
):
    x = PreparationSourcesFixture()
    row = x.operations[0]
    for field in ("tenant_id", "task_id"):
        neighbor = copy.copy(row)
        setattr(neighbor, field, uuid4())
        x.operations.append(neighbor)
    unrelated = copy.copy(row)
    unrelated.operation_id = uuid4()
    unrelated.operation_type = "agent_delivery"
    x.operations.append(unrelated)
    value = await x.collect()
    assert len(value.preparations) == 1
    assert value.preparations[0].operation_id == row.operation_id


async def test_native_id_of_different_operation_cannot_be_silently_omitted() -> None:
    x = PreparationSourcesFixture()
    x.operations[0].operation_type = "agent_delivery"
    with pytest.raises(InvalidMutation, match="unrelated operation"):
        await x.collect()


@pytest.mark.parametrize("action", ["task:read", "execution:read"])
@pytest.mark.parametrize("stage", ["before", "during", "after"])
async def test_current_reader_permission_is_required_at_each_source_fence(
    action: str, stage: str
) -> None:
    x = PreparationSourcesFixture()
    if stage == "before":
        x.denied.add(action)
    elif stage == "during":
        x.on_query = lambda n: x.denied.add(action) if n == 1 else None
    else:
        x.on_task = lambda n: x.denied.add(action) if n == 3 else None
    with pytest.raises(AuthorizationDenied):
        await x.collect()
    if stage == "before":
        assert x.sql_reads == 0 and not x.sql_gets


@pytest.mark.parametrize("field", ["tenant_id", "organization_id", "workspace_id"])
async def test_task_scope_mismatch_is_denied_before_sql(field: str) -> None:
    x = PreparationSourcesFixture()
    if field == "tenant_id":
        x.record = replace(x.record, tenant_id=uuid4())
    elif field == "organization_id":
        x.record = replace(x.record, organization_id=uuid4())
    else:
        x.record = replace(x.record, workspace_id=uuid4())
    with pytest.raises(ResourceNotFound if field == "tenant_id" else AuthorizationDenied):
        await x.collect()
    assert not x.sql_reads and not x.sql_gets


@pytest.mark.parametrize("stage", [2, 3])
async def test_current_task_revision_cannot_change_during_or_after_sql(stage: int) -> None:
    x = PreparationSourcesFixture()
    x.on_task = lambda n: x.change_task() if n == stage else None
    with pytest.raises(InvalidMutation, match="changed"):
        await x.collect()


@pytest.mark.parametrize("status", ["running", "continued_as_new"])
async def test_open_native_chain_cannot_claim_complete_sql_sources(status: str) -> None:
    x = PreparationSourcesFixture()
    run = x.native.runs[0]
    updates: dict[str, Any] = {"status": status}
    if status == "running":
        updates["closed_at"] = None
    else:
        updates.update(next_run_id="synthetic-next-run", continued_input_checksum="d" * 64)
    x.native = x.native.model_copy(update={"runs": (run.model_copy(update=updates),)})
    with pytest.raises(InvalidMutation, match="closed native chain"):
        await x.collect()
    assert not x.sql_reads


@pytest.mark.parametrize(
    "damage",
    [
        "target_type",
        "target_id",
        "state",
        "request_hash",
        "result_digest",
        "missing_receipt",
        "malformed_receipt",
        "doc_owner",
        "doc_scope",
        "doc_release",
        "doc_actor",
        "doc_operation",
        "run",
        "completed_run",
        "release_checksum",
        "input_revision",
        "input_digest",
    ],
)
async def test_original_operation_documents_must_match_the_native_owner(damage: str) -> None:
    x = PreparationSourcesFixture(snapshot=False)
    row = x.operations[0]
    assert row.external_receipt is not None
    body = cast(dict[str, Any], row.external_receipt)
    if damage in {"target_id", "doc_operation"}:
        if damage == "target_id":
            row.target_id = uuid4()
        else:
            body["bootstrap"]["preparation_operation_id"] = str(uuid4())
    elif damage in {"target_type", "state"}:
        setattr(row, damage, "synthetic-invalid")
    elif damage in {"request_hash", "result_digest"}:
        setattr(row, damage, "f" * 64)
    elif damage == "missing_receipt":
        row.external_receipt = None
    elif damage == "malformed_receipt":
        row.external_receipt = {"untrusted": PRIVATE_MARKER}
    elif damage in {"run", "completed_run"}:
        setattr(
            row, "first_run_id" if damage == "run" else "completed_run_id", "synthetic-other-run"
        )
    elif damage in {"doc_owner", "doc_scope", "doc_release", "doc_actor"}:
        c = body["bootstrap"]["inputs"]["context"]
        if damage == "doc_owner":
            c["owner_id"] = str(uuid4())
        elif damage == "doc_scope":
            c["scope"]["workspace_id"] = str(uuid4())
        elif damage == "doc_release":
            c["release"]["object_id"] = str(uuid4())
        else:
            c["actor_principal_id"] = str(uuid4())
    else:
        run = x.native.runs[0]
        x.native = x.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "target": run.target.model_copy(
                                update={damage: 2 if damage == "input_revision" else "f" * 64}
                            )
                        }
                    ),
                )
            }
        )
    if damage.startswith("doc_") or damage == "malformed_receipt":
        row.result_digest = payload_checksum(row.external_receipt)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("kind", ["initial", "resume", "restore"])
async def test_each_preparation_kind_rejects_misassigned_run_generation(kind: str) -> None:
    x = PreparationSourcesFixture(kind, snapshot=False)
    run = x.native.runs[0]
    changed = run.target.model_copy(
        update={"run_generation": 3, "parent_run_id": "synthetic-parent"}
    )
    x.native = x.native.model_copy(update={"runs": (run.model_copy(update={"target": changed}),)})
    with pytest.raises(InvalidMutation, match="another original Run"):
        await x.collect()


@pytest.mark.parametrize("field", ["namespace", "workflow_id", "first_run_id", "workflow_build_id"])
async def test_initial_document_requires_its_original_native_execution(field: str) -> None:
    x = PreparationSourcesFixture(snapshot=False)
    assert isinstance(x.doc, TaskAgentPreparationDocument)
    doc = x.doc.model_copy(update={field: "synthetic-foreign"})
    x.operations[0].external_receipt = doc.model_dump(mode="json")
    x.operations[0].result_digest = payload_checksum(x.operations[0].external_receipt)
    with pytest.raises(InvalidMutation):
        await x.collect()


@pytest.mark.parametrize("damage", ["insert", "delete", "rewrite", "task", "sql_task_missing"])
async def test_second_complete_sql_inventory_detects_concurrent_source_changes(damage: str) -> None:
    x = PreparationSourcesFixture(snapshot=False)

    def mutate(number: int) -> None:
        if number != 2:
            return
        if damage == "insert":
            x.add_document(
                x.doc.model_copy(
                    update={
                        "bootstrap": x.doc.bootstrap.model_copy(
                            update={"preparation_operation_id": uuid4()}
                        )
                    }
                )
            )
        elif damage == "delete":
            x.operations.clear()
        elif damage == "rewrite":
            x.operations[0].attempt_count += 1
        elif damage == "task":
            x.task.version += 1
        else:
            x.sql_task = None

    x.on_query = mutate
    with pytest.raises(InvalidMutation, match="changed"):
        await x.collect()


@pytest.mark.parametrize("byte_kind", ["single", "utf8", "aggregate"])
async def test_source_documents_are_bounded_by_complete_utf8_byte_count(byte_kind: str) -> None:
    x = PreparationSourcesFixture(snapshot=False)
    if byte_kind == "aggregate":
        for _ in range(32):
            x.add_document(
                x.doc.model_copy(
                    update={
                        "bootstrap": x.doc.bootstrap.model_copy(
                            update={"preparation_operation_id": uuid4()}
                        )
                    }
                )
            )
        body: dict[str, object] = {
            "padding": "x" * (262144 - len(json.dumps({"padding": ""}).encode()))
        }
        assert len(json.dumps(body).encode()) == 262144
        for row in x.operations:
            row.external_receipt = body.copy()
    elif byte_kind == "utf8":
        x.operations[0].external_receipt = {"padding": "电" * 100_000}
    else:
        x.operations[0].external_receipt = {"padding": "x" * 262144}
    with pytest.raises(InvalidMutation, match="complete byte bound"):
        await x.collect()


async def test_cancellation_is_not_hidden_as_a_source_validation_failure() -> None:
    x = PreparationSourcesFixture()

    def cancel(_: int) -> None:
        raise asyncio.CancelledError()

    x.on_query = cancel
    with pytest.raises(asyncio.CancelledError):
        await x.collect()


async def test_private_source_contract_rejects_receipt_and_duplicate_owner_forgeries() -> None:
    x = PreparationSourcesFixture()
    value = await x.collect()
    body = value.model_dump()
    body["preparations"] = [body["preparations"][0], body["preparations"][0]]
    with pytest.raises(ValidationError, match="unique"):
        EvaluationCasePreparationSources.model_validate(body)
    body = value.model_dump()
    body["preparations"][0]["receipt_checksum"] = "f" * 64
    with pytest.raises(ValidationError, match="original operation receipt"):
        EvaluationCasePreparationSources.model_validate(body)
