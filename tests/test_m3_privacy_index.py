"""Original Index/Run validation and IAM algorithms with explicit memory SQL ports.

These tests exercise record/select authorization and immutable bindings only.
The opaque closed-window verifier is a declared software port, not real native
closure, an actual archive, PostgreSQL evidence, or a privacy pass.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    InvalidMutation,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
    RuntimeWindowManifest,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.models import Evidence
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture

KIND = "evaluation_privacy_runtime_window_v1"


class MemoryIAM:
    """Only IAM fact storage is fake; the original evaluator makes decisions."""

    def __init__(self, f: Any, snapshot: EvaluationRunSnapshot, *, owner_deny: bool) -> None:
        self.subject, self.scope = f.subject, snapshot.scope
        self.enabled = True
        self.loads = 0
        self.denials: list[dict[str, Any]] = []

        def grant(
            effect: str, actions: tuple[str, ...], conditions: dict[str, object]
        ) -> PolicyGrant:
            return PolicyGrant(
                uuid4(),
                1,
                effect,
                actions,
                conditions,
                1,
                policy_checksum(effect=effect, actions=actions, conditions=conditions),
                ScopeType.TENANT,
            )

        owner: dict[str, object] = {"resource_owner": "actor"}
        self.grants = (
            grant("allow", ("evidence:create",), {}),
            grant("allow", ("evaluation:read",), {} if owner_deny else owner),
            *((grant("deny", ("evaluation:read",), owner),) if owner_deny else ()),
        )

    async def load(self, **values: Any) -> AuthorizationSnapshot | None:
        self.loads += 1
        if not self.enabled or (
            values["tenant_id"],
            values["principal_id"],
            values["actor_type"],
            values["authentication_method"],
        ) != (
            self.subject.tenant_id,
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
        ):
            return None
        context = ActorContext(
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
            self.subject.tenant_id,
            self.subject.principal_id,
            frozenset({cast(Any, self.scope.organization_id)}),
            frozenset({cast(Any, self.scope.workspace_id)}),
            correlation_id=values["correlation_id"],
            trace_id=values["trace_id"],
        )
        return AuthorizationSnapshot(context, self.grants)

    async def record_denial(self, **values: Any) -> None:
        self.denials.append(values)


class MemorySQL:
    def __init__(self, f: Any) -> None:
        self.f = f
        self.locks = 0
        self.on_lock: Any = None

    def __call__(self) -> MemorySQL:
        return self

    async def __aenter__(self) -> MemorySQL:
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass

    @asynccontextmanager
    async def begin(self) -> Any:
        before = {kind: list(rows) for kind, rows in self.f.rows.items()}
        try:
            yield
            await self.f.flush()
        except BaseException:
            self.f.rows = before
            self.f.pending = []
            raise

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> None:
        assert "pg_advisory_xact_lock" in str(statement)
        self.locks += 1
        if self.on_lock is not None:
            self.on_lock()

    def _evidence(self, query: Any) -> list[Any]:
        params = query.compile().params
        result = [
            row
            for row in self.f.rows.get(Evidence, [])
            if all(
                getattr(row, key.rsplit("_", 1)[0]) == value
                for key, value in params.items()
                if not key.startswith("param_")
            )
        ]
        return result[: params.get("param_1", len(result))]

    async def scalar(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is Evidence:
            values = self._evidence(query)
            return values[0] if values else None
        return await self.f.scalar(query)

    async def scalars(self, query: Any) -> Any:
        if query.column_descriptions[0]["entity"] is Evidence:
            return SimpleNamespace(all=lambda: self._evidence(query))
        # The original Store._receipt sees all real 180 fixture rows. Neither
        # validated_record nor _receipt is monkeypatched or replaced.
        return await self.f.scalars(query)

    def add(self, row: Any) -> None:
        self.f.add(row)

    async def flush(self) -> None:
        await self.f.flush()


async def setup(*, owner_deny: bool = False) -> SimpleNamespace:
    f = EvaluationRunSqlFixture()
    receipt = await f.writer.create(f.subject, f.request_run, "index-unit-original-180")
    row = f.rows[EvaluationRun][0]
    snapshot = EvaluationRunSnapshot.model_validate(row.snapshot)
    # This software storage setup uses the original writer's actual 180 rows.
    # Pin the current v2 source-plan contract and recompute each canonical input
    # digest, without claiming that any pre-dispatch producer actually ran.
    snapshot = snapshot.model_copy(
        update={
            "rules": snapshot.rules.model_copy(
                update={"privacy_witness_verifier_checksum": privacy_witness_verifier_checksum()}
            )
        }
    )
    snapshot = EvaluationRunSnapshot.model_validate(snapshot.model_dump())
    row.snapshot = snapshot.model_dump(mode="json")
    row.checksum = payload_checksum(row.snapshot)
    plan = compile_run_privacy_plan(snapshot)
    assignments = {(a.round_number, a.case_id): a for a in plan.assignments}
    for task in f.rows[EvaluationCaseTask]:
        assignment = assignments[task.round_number, task.case_id]
        assert task.task_id == assignment.task_id
        task.input_digest = assignment.input_digest
    assert len(f.rows[EvaluationCaseTask]) == len(receipt.tasks) == 180
    assert plan.window_id is not None
    binding = RuntimePrivacyBinding(
        scope=snapshot.scope,
        run_id=receipt.run_id,
        snapshot_checksum=plan.snapshot_checksum,
        source_plan_checksum=plan.checksum,
        window_id=plan.window_id,
    )
    producer = uuid4()
    reference = RuntimeArchiveReference(
        reference=JournalArchiveReference(
            artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64),
            upload_evidence_id=uuid4(),
            uploaded_by=f.subject.principal_id,
            size_bytes=2,
        ),
        scope=snapshot.scope,
        captured_at=datetime.now(UTC),
        producer_instance_id=producer,
    )
    values: dict[str, Any] = dict(
        binding=binding,
        producer_instances=(producer,),
        opening=reference,
        closing=reference,
        indexes=(reference,),
        business_sequence=2,
        business_checksum="b" * 64,
    )
    manifest = RuntimeWindowManifest.model_construct(source_checksum="0" * 64, **values)
    manifest = RuntimeWindowManifest.model_validate(
        {
            **manifest.model_dump(),
            "source_checksum": payload_checksum(
                manifest.model_dump(mode="json", exclude={"source_checksum"})
            ),
        }
    )
    capability = object()

    def verify(actual: object) -> tuple[RuntimeWindowManifest, dict[str, object]]:
        if actual is not capability:
            raise InvalidMutation("not this software port's opaque window")
        return manifest, {"software_port_only": True}

    sql = MemorySQL(f)
    iam = MemoryIAM(f, snapshot, owner_deny=owner_deny)
    index = SqlPrivacyWindowIndex(
        cast(async_sessionmaker[AsyncSession], sql),
        AuthorizationService(iam, iam),
        sealed_window_verifier=verify,
    )
    return SimpleNamespace(
        f=f,
        row=row,
        snapshot=snapshot,
        binding=binding,
        manifest=manifest,
        capability=capability,
        sql=sql,
        iam=iam,
        index=index,
    )


async def test_real_owner_only_allow_uses_original_run_owner_and_is_idempotent() -> None:
    x = await setup()
    first = await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert first.actor_id == x.f.subject.principal_id
    assert first.verification_status == "verified"
    assert await x.index.record(x.f.subject, x.capability, source_kind=KIND) == first
    assert len(x.f.rows[Evidence]) == 1 and x.sql.locks == 2


async def test_real_owner_conditional_deny_is_not_bypassed_by_missing_owner() -> None:
    x = await setup(owner_deny=True)
    with pytest.raises(AuthorizationDenied):
        await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert x.iam.denials and x.sql.locks == 0 and not x.f.rows.get(Evidence)


@pytest.mark.parametrize("changed", ["checksum", "opening", "row_identity"])
async def test_real_validated_record_rejects_original_full_row_changes(changed: str) -> None:
    x = await setup()
    if changed == "checksum":
        x.row.checksum = "0" * 64
    elif changed == "opening":
        opening = x.snapshot.journal_opening
        assert opening is not None
        changed_snapshot = x.snapshot.model_copy(
            update={
                "journal_opening": opening.model_copy(update={"size_bytes": opening.size_bytes + 1})
            }
        )
        # Plan equality cannot stand in for the full original Run checksum.
        assert compile_run_privacy_plan(changed_snapshot) == compile_run_privacy_plan(x.snapshot)
        x.row.snapshot = changed_snapshot.model_dump(mode="json")
    else:
        x.row.release_id = uuid4()
    with pytest.raises(InvalidMutation, match="row differs from its original snapshot"):
        await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert x.sql.locks == 0 and not x.f.rows.get(Evidence)


@pytest.mark.parametrize("changed", ["task_id", "input_digest"])
async def test_canonical_180_receipt_rejects_consistently_replaced_assignments(
    changed: str,
) -> None:
    x = await setup()
    task = x.f.rows[EvaluationCaseTask][-1]
    setattr(task, changed, uuid4() if changed == "task_id" else "0" * 64)
    with pytest.raises(InvalidMutation, match="exact original 180 assignments"):
        await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert x.sql.locks == 0 and not x.f.rows.get(Evidence)


async def test_real_receipt_change_after_lock_cannot_pass_initial_snapshot() -> None:
    x = await setup()

    def change_after_lock() -> None:
        x.row.created_at += timedelta(seconds=1)

    x.sql.on_lock = change_after_lock
    with pytest.raises(InvalidMutation, match="Original Run changed"):
        await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert x.sql.locks == 1 and not x.f.rows.get(Evidence)


async def test_idempotent_replay_reauthorizes_after_actual_advisory_lock_boundary() -> None:
    x = await setup()
    first = await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    loads_before = x.iam.loads

    def revoke_after_lock() -> None:
        x.iam.enabled = False

    x.sql.on_lock = revoke_after_lock
    with pytest.raises(AuthorizationDenied):
        await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert x.iam.loads == loads_before + 2 and x.sql.locks == 2
    assert len(x.f.rows[Evidence]) == 1 and x.f.rows[Evidence][0].id == first.id


async def test_run_binding_select_uses_the_original_window_without_synthetic_case() -> None:
    x = await setup()
    first = await x.index.record(x.f.subject, x.capability, source_kind=KIND)
    assert isinstance(x.binding, RuntimePrivacyBinding)
    assert await x.index.select(x.binding, KIND) == first
