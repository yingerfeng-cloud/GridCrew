"""Real SQL over an explicit reduced SQLite port; PostgreSQL UUID text is bridged only here."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts.execution import TaskDeliverableView
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    Task,
    TaskDeliverable,
)
from gridcrew_persistence.tasks import _task_deliverable_link_matches
from pydantic import ValidationError
from sqlalchemy import JSON, Column, MetaData, String, Table, create_engine, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.sqlite.base import SQLiteCompiler
from sqlalchemy.sql.sqltypes import Uuid

from tests.fixtures.m3_task_deliverable_reads import TaskDeliverableRows


class _PostgresUuidTextCompiler(SQLiteCompiler):
    def visit_cast(self, cast: Any, **kwargs: Any) -> str:
        # Explicit software-port bridge: SQLite stores UUIDs as32hex while
        # PostgreSQL CAST(uuid AS VARCHAR) exposes hyphens. No production override.
        if isinstance(cast.clause.type, Uuid) and isinstance(cast.type, String):
            expression = self.process(cast.clause, **kwargs)
            assert isinstance(expression, str)
            return "uuid_text(" + expression + ")"
        parent: Callable[..., str] = super().visit_cast
        return parent(cast, **kwargs)


class QueryFixture(TaskDeliverableRows):
    def __init__(self) -> None:
        self.engine = create_engine("sqlite://")
        self.engine.dialect.statement_compiler = _PostgresUuidTextCompiler
        with self.engine.connect() as db:
            driver = db.connection.driver_connection
            assert driver is not None
            driver.create_function("uuid_text", 1, lambda v: str(UUID(v)))
        self.schema = MetaData()
        self.tables = {}
        for model in (
            TaskDeliverable,
            ArtifactVersion,
            ArtifactEvidenceLink,
            Evidence,
            ActivityOperation,
        ):
            self.tables[model] = Table(
                model.__tablename__,
                self.schema,
                *(
                    Column(
                        c.name,
                        JSON() if isinstance(c.type, JSONB) else c.type,
                        primary_key=c.primary_key,
                        nullable=True,
                    )
                    for c in model.__table__.columns
                ),
            )
        self.schema.create_all(self.engine)
        super().__init__()

    def seed(self, *, extra: bool = False) -> None:
        with self.engine.begin() as db:
            for model, row in (
                (TaskDeliverable, self.delivery),
                (ArtifactVersion, self.version),
                (ArtifactEvidenceLink, self.link),
                (Evidence, self.evidence),
                (ActivityOperation, self.operation),
            ):
                db.execute(self.tables[model].insert(), row)
            if extra:
                other = uuid4()
                link, proof = deepcopy(self.link), deepcopy(self.evidence)
                link.update(id=uuid4(), evidence_id=other)
                proof.update(id=other)
                proof["verification_details"]["task_id"] = str(uuid4())
                db.execute(self.tables[ArtifactEvidenceLink].insert(), link)
                db.execute(self.tables[Evidence].insert(), proof)

    def rows(self) -> list[Any]:
        t = Task(
            id=self.task.id,
            tenant_id=self.task.tenant_id,
            organization_id=self.task.organization_id,
            workspace_id=self.task.workspace_id,
        )
        query = (
            select(TaskDeliverable.artifact_id, ArtifactEvidenceLink.evidence_id)
            .join(
                ArtifactVersion,
                (ArtifactVersion.tenant_id == TaskDeliverable.tenant_id)
                & (ArtifactVersion.artifact_id == TaskDeliverable.artifact_id)
                & (ArtifactVersion.version == TaskDeliverable.artifact_version),
            )
            .join(
                ArtifactEvidenceLink,
                (ArtifactEvidenceLink.tenant_id == TaskDeliverable.tenant_id)
                & (ArtifactEvidenceLink.artifact_id == TaskDeliverable.artifact_id)
                & (ArtifactEvidenceLink.artifact_version == TaskDeliverable.artifact_version)
                & (ArtifactEvidenceLink.status == "active")
                & _task_deliverable_link_matches(t),
            )
            .where(TaskDeliverable.tenant_id == t.tenant_id, TaskDeliverable.task_id == t.id)
        )
        with self.engine.connect() as db:
            return list(db.execute(query))


def test_agent_metadata_uses_one_actual_receipt_and_not_other_task_supports() -> None:
    f = QueryFixture()
    f.seed(extra=True)
    assert f.rows() == [(f.output, f.proof_id)]


@pytest.mark.parametrize("state", ["applied", "compensated"])
def test_current_and_abandoned_agent_metadata_remain_readable(state: str) -> None:
    f = QueryFixture()
    f.operation["state"] = state
    f.seed()
    assert len(f.rows()) == 1


@pytest.mark.parametrize(
    "field", ["tenant_id", "task_id", "target_id", "target_type", "operation_type", "state"]
)
def test_another_or_unfinished_operation_does_not_lend_evidence(field: str) -> None:
    f = QueryFixture()
    f.operation[field] = uuid4() if field in {"tenant_id", "task_id", "target_id"} else "different"
    f.seed()
    assert f.rows() == []


@pytest.mark.parametrize(
    "field",
    ["task_id", "evidence_id", "output_artifact_id", "output_artifact_version", "output_checksum"],
)
def test_receipt_must_bind_exact_task_and_output(field: str) -> None:
    f = QueryFixture()
    f.operation["external_receipt"][field] = (
        2 if field == "output_artifact_version" else str(uuid4())
    )
    f.seed()
    assert f.rows() == []


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "organization_id",
        "workspace_id",
        "source_kind",
        "source",
        "verification_status",
    ],
)
def test_agent_evidence_scope_and_kind_are_exact(field: str) -> None:
    f = QueryFixture()
    f.evidence[field] = uuid4() if field.endswith("_id") else "different"
    f.seed()
    assert f.rows() == []


@pytest.mark.parametrize(
    "field", ["task_id", "profile", "artifact_id", "artifact_version", "checksum"]
)
def test_agent_evidence_cannot_describe_another_task_or_output(field: str) -> None:
    f = QueryFixture()
    doc = f.evidence["verification_details"]
    target = doc if field in {"task_id", "profile"} else doc["output"]
    target[field] = 2 if field == "artifact_version" else str(uuid4())
    f.seed()
    assert f.rows() == []


@pytest.mark.parametrize(
    "field,value",
    [("status", "revoked"), ("relation_type", "upload_source"), ("artifact_version", 2)],
)
def test_revoked_unrelated_or_wrong_version_link_is_hidden(field: str, value: Any) -> None:
    f = QueryFixture()
    f.link[field] = value
    f.seed()
    assert f.rows() == []


def test_legacy_m2_verification_metadata_keeps_original_relation() -> None:
    f = QueryFixture()
    f.delivery["relation_type"] = "verification_result"
    f.link["relation_type"] = "verification_result"
    f.evidence["source_kind"] = "workflow_activity"
    f.seed()
    assert len(f.rows()) == 1


def test_generic_supports_does_not_attach_to_legacy_m2() -> None:
    f = QueryFixture()
    f.delivery["relation_type"] = "verification_result"
    f.seed()
    assert f.rows() == []


@pytest.mark.parametrize("relation", ["verification_result", "agent_result"])
def test_public_task_contract_accepts_both_real_deliverable_kinds(
    relation: Literal["verification_result", "agent_result"],
) -> None:
    assert (
        TaskDeliverableView(
            artifact_id=uuid4(),
            artifact_version=1,
            relation_type=relation,
            checksum="a" * 64,
            evidence_id=uuid4(),
        ).relation_type
        == relation
    )


def test_public_task_contract_still_rejects_arbitrary_support_relations() -> None:
    with pytest.raises(ValidationError):
        TaskDeliverableView.model_validate(
            {
                "artifact_id": uuid4(),
                "artifact_version": 1,
                "relation_type": "supports",
                "checksum": "a" * 64,
                "evidence_id": uuid4(),
            }
        )
