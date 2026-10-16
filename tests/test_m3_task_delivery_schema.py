"""Offline schema/catalog checks only; prepared constraints still need real PostgreSQL."""

import ast
import re
from pathlib import Path
from typing import cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_delivery import TASK_DELIVERY_KIND, TASK_DELIVERY_SOURCE
from gridcrew_persistence.models import ActivityOperation, TaskDeliverable
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateIndex

from tests.fixtures.m3_task_delivery_publication import publication_fixture


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0044_m3_task_agent_delivery.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


@pytest.mark.parametrize(
    "model,name",
    [(ActivityOperation, "uq_agent_delivery_task"), (TaskDeliverable, "uq_task_agent_delivery")],
)
def test_one_original_task_publication_indexes_match_the_saved_migration(
    model: type[ActivityOperation] | type[TaskDeliverable], name: str
) -> None:
    table = cast(Table, model.__table__)
    index = next(i for i in table.indexes if i.name == name)
    compiled = str(CreateIndex(index).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]

    def normalized(value: str) -> str:
        return re.sub(r"[\s,]", "", value)

    assert normalized(compiled) in normalized(ddl())
    assert index.unique and [c.name for c in index.columns] == ["tenant_id", "task_id"]


@pytest.mark.parametrize(
    "kind,reason",
    [
        (TASK_DELIVERY_KIND, "controlled runtime producer"),
        (" " + TASK_DELIVERY_KIND + " ", "must be trimmed"),
    ],
)
async def test_public_evidence_creation_cannot_forge_a_final_task_delivery(
    monkeypatch: pytest.MonkeyPatch, kind: str, reason: str
) -> None:
    d, _ = await publication_fixture(monkeypatch)
    c = d.request.decision.inputs.context
    before = {m: len(rs) for m, rs in d.f.f.f.rows.items()}
    with pytest.raises(InvalidMutation, match=reason):
        await d.f.artifacts.create_evidence(
            d.f.f.f.f.collector,
            workspace_id=c.scope.workspace_id,
            source_kind=kind,
            source=TASK_DELIVERY_SOURCE,
            request_id=None,
            service_or_model_version=None,
            data_time=None,
            checksum="0" * 64,
            idempotency_key="cannot-forge-task-delivery",
        )
    assert {m: len(rs) for m, rs in d.f.f.f.rows.items()} == before
