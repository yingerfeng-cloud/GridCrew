"""Publication software origins and actual SQL on a reduced in-memory SQLite schema.

The 180-case judgments and dependency catalog below are explicit test vectors,
not model, deployment or publication acceptance evidence. PostgreSQL locks,
constraints, triggers and role grants are not exercised by this SQLite port.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.employee_publications import EmployeePublicationService
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.policy import policy_checksum
from gridcrew_application.publication_funding import PublicationFundingService
from gridcrew_application.registry_resolution import DependencyClosure, ResolvedDependency
from gridcrew_contracts.employee_publications import RequestEmployeePublication
from gridcrew_contracts.evaluation_results import EvaluationResultView
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_domain.assembly import DependencyDescriptor
from gridcrew_persistence.assembly_candidates import candidate_history
from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.models import (
    Base,
    DigitalEmployee,
    EmployeeRelease,
    Organization,
    Position,
    Principal,
    TenantMembership,
)
from gridcrew_persistence.publication_funding import SqlPublicationFundingReader
from sqlalchemy import (
    ARRAY,
    JSON,
    Column,
    DateTime,
    MetaData,
    Table,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, attributes

from tests.fixtures.m3_evaluation_comparisons import ComparisonReadPort, rebuild_view
from tests.fixtures.m3_publication_funding import FundingSqlPort, PublisherFixture


def passed_vector(view: EvaluationResultView) -> EvaluationResultView:
    """Typed positive software vector only; never used by the default application."""
    body = view.model_dump(mode="json")
    j = body["judgment"]
    for c in j["cases"]:
        for a in c["assertions"]:
            a.update(status="passed", reason="software_positive_source")
        c.update(status="passed", routing_correct=True)
        c["decisions"].update(
            before_repair_valid=1,
            before_repair_invalid=0,
            after_repair_valid=0,
            after_repair_invalid=0,
            unresolved=0,
        )
    for r in j["rounds"]:
        r.update(actual_round_budget="passed", actual_position_budget="passed")
        r["cost"].update(
            known_actual_cases=60,
            unknown_actual_cases=0,
            confirmed_case_subtotal_cny="6",
            actual_amount_cny="6",
            estimated_amount_cny="5",
        )
        for key, count in (("decision", 60), ("normal_case", 10)):
            r["latency"][key].update(
                sample_count=count,
                unknown_samples=0,
                missing_cases=0,
                p95_ns=1_000_000_000,
                status="passed",
            )
        r["latency"]["status"] = "passed"
    j["total_cost"].update(
        known_actual_cases=180,
        unknown_actual_cases=0,
        confirmed_case_subtotal_cny="18",
        actual_amount_cny="18",
        estimated_amount_cny="15",
    )
    if view.judgment.profile == "gridcrew.evaluation.run-judgment.v2":
        for c in j["cases"]:
            c.update(
                model_send_count=1,
                test_budget_exposure_ceiling_cny="0.1",
                retained_unknown_cost_calls=0,
            )
        for r in j["rounds"]:
            r.update(
                actual_round_budget="unknown",
                actual_position_budget="unknown",
                test_round_budget="passed",
                test_position_budget="passed",
                test_budget_exposure_ceiling_cny="6",
            )
            r["cost"].update(
                known_actual_cases=0,
                unknown_actual_cases=60,
                confirmed_case_subtotal_cny=None,
                actual_amount_cny=None,
                estimated_amount_cny="6",
                test_calculated_amount_cny="6",
            )
        j["total_cost"].update(
            known_actual_cases=0,
            unknown_actual_cases=180,
            confirmed_case_subtotal_cny=None,
            actual_amount_cny=None,
            estimated_amount_cny="18",
            test_calculated_amount_cny="18",
        )
    return rebuild_view(body)


class PublicationSessionPort:
    def __init__(self, owner: "PublicationSqlPort") -> None:
        self.owner = owner

    async def __aenter__(self) -> "PublicationSessionPort":
        self.session = Session(self.owner.engine, autoflush=False)
        return self

    async def __aexit__(self, *_: object) -> None:
        self.session.close()
        with self.owner.engine.connect() as c:
            c.exec_driver_sql("PRAGMA query_only=OFF")

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[None]:
        with self.session.begin():
            yield

    def normalize(self, value: Any) -> Any:
        state = inspect(value, raiseerr=False) if value is not None else None
        if state is not None and hasattr(state, "mapper"):
            for c in state.mapper.columns:
                v = getattr(value, c.key)
                if isinstance(c.type, DateTime) and isinstance(v, datetime) and v.tzinfo is None:
                    attributes.set_committed_value(value, c.key, v.replace(tzinfo=UTC))
        return value

    async def execute(self, query: Any, params: Any = None) -> Any:
        sql = str(query)
        self.owner.queries.append(sql)
        if sql.startswith("SET TRANSACTION"):
            self.session.connection().exec_driver_sql("PRAGMA query_only=ON")
            return None
        if "pg_advisory_xact_lock" in sql:
            # Explicit PostgreSQL lock port. This is not evidence that SQLite has that lock.
            self.owner.advisory_keys.append(params["key"])
            return self.session.execute(text("SELECT 1"))
        result = self.session.execute(query, params)
        if getattr(query, "is_select", False):
            frozen = result.freeze()
            for row in frozen().all():
                for value in row:
                    self.normalize(value)
            return frozen()
        return result

    async def scalar(self, query: Any) -> Any:
        self.owner.queries.append(str(query))
        if "transaction_timestamp" in str(query):
            return self.owner.clock
        return self.normalize(self.session.scalar(query))

    async def scalars(self, query: Any) -> Any:
        self.owner.queries.append(str(query))
        values = [self.normalize(v) for v in self.session.scalars(query).all()]
        return SimpleNamespace(all=lambda: values)

    def add(self, value: Any) -> None:
        self.session.add(value)

    async def flush(self) -> None:
        self.session.flush()


class PublicationSqlPort:
    def __init__(self) -> None:
        funding = FundingSqlPort()
        self.engine, self.queries = funding.engine, funding.queries
        self.clock = datetime.now(UTC) - timedelta(seconds=1)
        self.advisory_keys: list[str] = []
        # No production FK, CHECK, immutable trigger, grant or row-lock claim.
        schema = MetaData()
        for table in Base.metadata.tables.values():
            Table(
                table.name,
                schema,
                *[
                    Column(
                        c.name,
                        JSON() if isinstance(c.type, (JSONB, ARRAY)) else c.type,
                        primary_key=c.primary_key,
                        nullable=True,
                    )
                    for c in table.columns
                ],
            )
        schema.create_all(self.engine)
        self.schema = schema
        with self.engine.begin() as c:
            c.execute(update(ModelBudgetReservation).values(sent_at=self.clock))
            c.execute(
                update(ModelBudgetAccount)
                .where(ModelBudgetAccount.kind == "daily")
                .values(
                    bucket_key="daily:"
                    + self.clock.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
                )
            )

    def __call__(self) -> PublicationSessionPort:
        return PublicationSessionPort(self)


class PublicationReadPort(ComparisonReadPort):
    def __init__(
        self, iam: PublisherFixture, *, rules: FrozenEvaluationRules | None = None
    ) -> None:
        super().__init__(rules=rules)
        self.iam = iam

    async def permissions(self, subject: Any) -> Any:
        if self.revoked:
            raise AuthorizationDenied("explicit publication source reader revoked")
        snapshot = await self.iam.authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None:
            raise AuthorizationDenied("explicit current IAM port revoked")
        return snapshot


class PublicationFixture:
    def __init__(
        self,
        monkeypatch: Any,
        *,
        passed: bool = False,
        usage_based: bool = False,
        pinned_rules: bool = False,
    ) -> None:
        self.iam = PublisherFixture()
        rules: FrozenEvaluationRules | None
        if pinned_rules:
            from gridcrew_application.evaluation_observers import pinned_evaluation_rules

            rules = pinned_evaluation_rules(usage_based=usage_based)
        else:
            rules = evaluation_rules(usage_based=True) if usage_based else None
        self.reader = PublicationReadPort(self.iam, rules=rules)
        self.left, self.right = list(self.reader.sources.values())
        self.iam.history = self.right.candidate
        self.subject = self.iam.subject
        self.sql = PublicationSqlPort()
        self.sessions = cast(async_sessionmaker[AsyncSession], self.sql)
        self.dependencies_available = True
        self.dependency_reads = self.dependency_locks = 0
        self.native_checks = 0
        if passed:
            self.reader.views = {k: passed_vector(v) for k, v in self.reader.views.items()}
        self.rules = lambda: self.right.run.snapshot.rules
        original_load = self.iam.load

        async def load(**args: Any) -> Any:
            snapshot = await original_load(**args)
            if snapshot is None:
                return None
            actions = (
                "employee_release:publish",
                "employee_release:read",
                "employee_assembly:read",
            )
            grants = tuple(
                replace(
                    g,
                    actions=actions,
                    checksum=policy_checksum(
                        effect=g.effect, actions=actions, conditions=g.conditions
                    ),
                )
                for g in snapshot.grants
            )
            return replace(snapshot, grants=grants)

        monkeypatch.setattr(self.iam, "load", load)
        self.assembly = cast(
            AssemblyDraftService, SimpleNamespace(get_candidate_history=self.candidate)
        )
        funding = PublicationFundingService(
            self.iam.authorization,
            self.assembly,
            SqlPublicationFundingReader(self.sessions, test_costs_enabled=usage_based),
            test_costs_enabled=usage_based,
        )
        self.store = SqlEmployeePublications(
            self.sessions, self.iam.authorization, self.rules, allow_usage_based=usage_based
        )
        self.service = EmployeePublicationService(
            self.assembly,
            funding,
            self.reader,
            self.store,
            self.rules,
            allow_usage_based=usage_based,
        )

        async def resolve(
            service: Any, subject: Any, content: Any, scope: Any, *, writing: bool
        ) -> DependencyClosure:
            assert service is self.assembly and writing
            self.dependency_reads += 1
            if not self.dependencies_available:
                raise InvalidMutation("explicit dependency version is unavailable")
            manifest = self.right.candidate.receipt.snapshot.dependency_manifest
            return DependencyClosure(
                scope,
                tuple(
                    ResolvedDependency(
                        self.descriptor(n.descriptor),
                        tuple(self.descriptor(d) for d in n.dependencies),
                    )
                    for n in manifest.nodes
                ),
            )

        async def locks(session: Any, context: Any, manifest: Any) -> None:
            self.dependency_locks += 1
            if not self.dependencies_available:
                raise InvalidMutation("explicit dependency changed at commit boundary")

        monkeypatch.setattr(
            "gridcrew_application.employee_publications.resolve_candidate_dependencies", resolve
        )
        monkeypatch.setattr(
            "gridcrew_persistence.employee_publications.lock_dependency_manifest", locks
        )
        self.seed()

    @staticmethod
    def descriptor(value: Any) -> DependencyDescriptor:
        return DependencyDescriptor(
            asset_reference_from_contract(value.reference),
            value.binding_id,
            value.implementation_digest,
            value.input_schema_checksum,
            value.output_schema_checksum,
        )

    def seed(self) -> None:
        c = self.right.candidate.receipt
        s = c.snapshot
        with self.sql.engine.begin() as db:

            def add(model: Any, values: dict[str, Any]) -> None:
                db.execute(self.sql.schema.tables[model.__tablename__].insert(), values)

            add(
                Organization,
                {"id": s.scope.organization_id, "tenant_id": s.scope.tenant_id, "status": "active"},
            )
            for n, identity in enumerate((s.employee.principal_id, s.employee.owner_principal_id)):
                add(
                    Principal,
                    {
                        "id": identity,
                        "actor_type": "digital_employee" if n == 0 else "human",
                        "status": "active",
                    },
                )
                add(
                    TenantMembership,
                    {
                        "id": UUID(int=9000 + n),
                        "tenant_id": s.scope.tenant_id,
                        "principal_id": identity,
                        "status": "active",
                    },
                )
            add(
                DigitalEmployee,
                {
                    "id": s.employee_id,
                    "tenant_id": s.scope.tenant_id,
                    "principal_id": s.employee.principal_id,
                    "owner_principal_id": s.employee.owner_principal_id,
                    "position_id": s.content.position.object_id,
                    "status": "active",
                    "version": 1,
                },
            )
            add(
                Position,
                {
                    "id": s.content.position.object_id,
                    "tenant_id": s.scope.tenant_id,
                    "organization_id": s.scope.organization_id,
                    "status": "active",
                    "version": s.content.position.version,
                },
            )
            for source in (self.left, self.right):
                h = source.candidate
                c = h.receipt
                s = c.snapshot
                add(
                    EmployeeRelease,
                    {
                        "id": c.release_id,
                        "tenant_id": s.scope.tenant_id,
                        "digital_employee_id": s.employee_id,
                        "release_version": s.release_version,
                        "workflow_type": s.workflow.type,
                        "workflow_build_id": s.workflow.build_id,
                        "workflow_contract_version": s.workflow.contract_version,
                        "input_schema": s.input_schema,
                        "output_schema": s.output_schema,
                        "dependency_manifest": s.dependency_manifest.model_dump(mode="json"),
                        "snapshot": s.model_dump(mode="json"),
                        "checksum": c.checksum,
                        "dependency_checksum": s.dependency_checksum,
                        "source_kind": "assembly",
                        "status": "executable",
                        "assembled_by": h.assembled_by,
                        "assembled_at": h.assembled_at,
                        "draft_id": s.draft_id,
                        "draft_revision": s.draft_revision,
                    },
                )
                add(
                    EmployeeEvaluationContext,
                    {
                        "id": c.evaluation_context_id,
                        "tenant_id": s.scope.tenant_id,
                        "employee_id": s.employee_id,
                        "organization_id": s.scope.organization_id,
                        "workspace_id": c.evaluation_workspace_id,
                        "principal_id": c.evaluation_principal_id,
                    },
                )
                add(
                    EmployeeReleaseEvaluationBinding,
                    {
                        "tenant_id": s.scope.tenant_id,
                        "employee_id": s.employee_id,
                        "release_id": c.release_id,
                        "context_id": c.evaluation_context_id,
                    },
                )
            for value in self.reader.views.values():
                d = value.receipt.document
                add(
                    EvaluationResult,
                    {
                        "id": d.result_id,
                        "tenant_id": d.scope.tenant_id,
                        "organization_id": d.scope.organization_id,
                        "workspace_id": d.scope.workspace_id,
                        "run_id": d.run_id,
                        "run_checksum": d.run_checksum,
                        "journal_collection_id": d.journal_collection_id,
                        "request_key": "explicit-software-source",
                        "request_hash": "a" * 64,
                        "result_checksum": d.result_checksum,
                        "document_checksum": value.receipt.evidence_checksum,
                        "document": d.model_dump(mode="json"),
                        "summary": value.judgment.model_dump(
                            mode="json", exclude={"cases", "rounds"}
                        ),
                        "status": d.status,
                        "publication_qualification": "not_issued",
                        "evidence_id": value.receipt.evidence_id,
                        "created_by": d.created_by,
                        "created_at": d.created_at,
                    },
                )

    async def candidate(self, subject: Any, release_id: UUID) -> Any:
        async with self.sessions() as session:
            result = await candidate_history(session, subject.tenant_id, release_id)
            if result is None:
                from gridcrew_application import ResourceNotFound

                raise ResourceNotFound("explicit scoped candidate origin not found")
            return result

    def request(self, *, comparison: bool = False) -> RequestEmployeePublication:
        r = self.right.run.snapshot
        d = self.reader.views[r.run_id].receipt.document
        b = self.reader.views[self.left.run.snapshot.run_id].receipt.document
        return RequestEmployeePublication(
            candidate_checksum=self.right.candidate.receipt.checksum,
            dependency_checksum=r.dependency_checksum,
            evaluation_run_id=r.run_id,
            evaluation_result_id=d.result_id,
            baseline_run_id=b.run_id if comparison else None,
            baseline_result_id=b.result_id if comparison else None,
        )

    async def prepare(self, *, comparison: bool = False, key: str = "software-publication") -> Any:
        return await self.service.request(
            self.subject,
            self.right.candidate.receipt.release_id,
            self.request(comparison=comparison),
            key,
        )

    async def verify_native_port(self) -> None:
        self.native_checks += 1

    async def execute(self, operation: Any) -> Any:
        stored = await self.store.get(self.subject.tenant_id, operation.reference.operation_id)
        assert stored is not None
        return await self.service.execute(stored, str(uuid4()), self.verify_native_port)

    def count(self, table: str) -> int:
        with self.sql.engine.connect() as db:
            from sqlalchemy import func

            return int(
                db.scalar(select(func.count()).select_from(self.sql.schema.tables[table])) or 0
            )
