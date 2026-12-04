"""SQL statement and hydration checks with an explicit session double, no database proof."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any, cast

import pytest
from gridcrew_application.registry import RegistrySnapshotInvalid
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_persistence.registry import OBJECTS, VERSIONS, SqlRegistryStore
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture


class Rows:
    def __init__(self, rows: Sequence[Any]) -> None:
        self.rows = rows

    def all(self) -> Sequence[Any]:
        return self.rows


class QuerySession:
    def __init__(self, pairs: dict[AssetKind, tuple[Any, Any]]) -> None:
        self.pairs = pairs
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> QuerySession:
        return self

    async def __aexit__(self, *args: object) -> None:
        pass

    def capture(self, statement: Any) -> AssetKind:
        compiled = statement.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
        self.queries.append((str(compiled), compiled.params))
        entity = statement.column_descriptions[0]["entity"]
        return next(kind for kind in self.pairs if entity in (OBJECTS[kind], VERSIONS[kind]))

    async def scalars(self, statement: Any) -> Rows:
        return Rows((self.pairs[self.capture(statement)][1],))

    async def execute(self, statement: Any) -> Rows:
        return Rows((self.pairs[self.capture(statement)],))


def fixture() -> tuple[SqlRegistryStore, QuerySession, DecisionFixture]:
    decision = DecisionFixture()
    pairs = {}
    for value in decision.records.values():
        ref = value.reference
        parent = OBJECTS[ref.kind](
            id=ref.object_id,
            tenant_id=ref.scope.tenant_id,
            organization_id=ref.scope.organization_id,
            workspace_id=ref.scope.workspace_id,
            owner_principal_id=decision.subject.principal_id,
            business_key="software.graph",
            name="software graph",
            status="active",
            revision=3,
            current_version=ref.version,
        )
        row = VERSIONS[ref.kind](
            tenant_id=ref.scope.tenant_id,
            object_id=ref.object_id,
            version=ref.version,
            snapshot=value.snapshot_payload(),
            checksum=ref.checksum,
        )
        pairs[ref.kind] = row, parent
    session = QuerySession(pairs)
    return (
        SqlRegistryStore(cast(async_sessionmaker[AsyncSession], lambda: session)),
        session,
        decision,
    )


async def test_batch_queries_fetch_only_requested_kinds_objects_and_exact_version_pairs() -> None:
    store, session, decision = fixture()
    references = tuple(value.reference for value in decision.records.values())
    keys = tuple((ref.kind, ref.object_id) for ref in references)
    records = await store.get_objects(decision.subject.tenant_id, keys)
    assert {(record.kind, record.id) for record in records} == set(keys)
    assert len(session.queries) == 2
    for sql, params in session.queries:
        assert "tenant_id =" in sql and ".id IN" in sql
        assert decision.subject.tenant_id in params.values()
        assert set(next(value for value in params.values() if isinstance(value, list))) <= {
            ref.object_id for ref in references
        }
    session.queries.clear()
    versions = await store.get_versions(decision.subject.tenant_id, references)
    assert {value.reference for value in versions} == set(references)
    assert len(session.queries) == 2
    for sql, params in session.queries:
        assert " JOIN " in sql and sql.count("tenant_id =") == 3
        assert ".object_id," in sql and ".version) IN" in sql
        pins = next(value for value in params.values() if isinstance(value, list))
        assert set(pins) <= {(ref.object_id, ref.version) for ref in references}
    session.queries.clear()
    assert await store.get_objects(decision.subject.tenant_id, ()) == ()
    assert await store.get_versions(decision.subject.tenant_id, ()) == ()
    assert session.queries == []


@pytest.mark.parametrize("damage", ["checksum", "parent_scope", "version", "kind"])
async def test_batch_hydration_keeps_original_snapshot_and_parent_identity_checks(
    damage: str,
) -> None:
    store, session, decision = fixture()
    value = next(iter(decision.records.values()))
    row, parent = session.pairs[value.reference.kind]
    if damage == "checksum":
        row.checksum = "f" * 64
    elif damage == "parent_scope":
        parent.organization_id = None
        parent.workspace_id = None
    elif damage == "version":
        row.version += 1
    else:
        other = next(
            item
            for item in decision.records.values()
            if item.reference.kind != value.reference.kind
        )
        row.snapshot, row.checksum = other.snapshot_payload(), other.reference.checksum
    with pytest.raises(RegistrySnapshotInvalid):
        await store.get_versions(decision.subject.tenant_id, (value.reference,))


async def test_batch_guards_reject_foreign_tenants_kinds_and_excess_size_before_sql() -> None:
    store, session, decision = fixture()
    ref = next(iter(decision.records.values())).reference
    for reference in (
        replace(ref, scope=AssetScope(decision.subject.principal_id)),
        replace(ref, kind=AssetKind.MODEL_POLICY),
    ):
        with pytest.raises(RegistrySnapshotInvalid):
            await store.get_versions(decision.subject.tenant_id, (reference,))
    with pytest.raises(RegistrySnapshotInvalid):
        await store.get_versions(decision.subject.tenant_id, (ref,) * 129)
    with pytest.raises(RegistrySnapshotInvalid):
        await store.get_objects(decision.subject.tenant_id, ((ref.kind, ref.object_id),) * 129)
    assert session.queries == []
