"""Actual governance SQL over the declared reduced SQLite and IAM/dependency software ports."""

from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

from gridcrew_application.employee_activations import EmployeeActivationService
from gridcrew_application.policy import policy_checksum
from gridcrew_application.workforce import WorkforceService
from gridcrew_contracts.employee_activations import (
    ChangeEmployeeWorkspaceActivations,
    WorkspaceActivationTarget,
)
from gridcrew_contracts.employee_publications import RequestEmployeePublication
from gridcrew_persistence.assembly_models import EmployeeAssemblyDraft
from gridcrew_persistence.employee_activations import SqlEmployeeActivations
from gridcrew_persistence.execution import SqlExecutionFactStore
from gridcrew_persistence.models import DigitalEmployee, Principal, Tenant, Workspace
from gridcrew_persistence.workforce import SqlWorkforceStore
from sqlalchemy import select, update

from tests.fixtures.m3_employee_publications import (
    PublicationFixture,
    PublicationSessionPort,
    PublicationSqlPort,
)


class ActivationSessionPort(PublicationSessionPort):
    async def get(self, model: Any, identity: Any) -> Any:
        return self.normalize(self.session.get(model, identity))


class ActivationSqlPort(PublicationSqlPort):
    def __call__(self) -> ActivationSessionPort:
        return ActivationSessionPort(self)


class ActivationFixture(PublicationFixture):
    def __init__(self, monkeypatch: Any) -> None:
        monkeypatch.setattr(
            "tests.fixtures.m3_employee_publications.PublicationSqlPort", ActivationSqlPort
        )
        super().__init__(monkeypatch, passed=True)
        self.spaces = (uuid4(), uuid4())
        self.permission_spaces = set(self.spaces)
        self.denied_actions: set[str] = set()
        original = self.iam.load

        async def load(**args: Any) -> Any:
            source = await original(**args)
            if source is None:
                return None
            actions = tuple(
                a
                for a in (
                    "employee_release:publish",
                    "employee_release:read",
                    "employee_assembly:read",
                    "employee_release:activate",
                    "employee_release:rollback",
                    "employee_release:revoke",
                    "digital_employee:read",
                    "digital_employee:manage",
                    "workspace:read",
                    "workspace:update",
                    "workspace_membership:manage",
                )
                if a not in self.denied_actions
            )
            grants = tuple(
                replace(
                    g,
                    actions=actions,
                    workspace_scope=frozenset(self.permission_spaces),
                    checksum=policy_checksum(
                        effect=g.effect, actions=actions, conditions=g.conditions
                    ),
                )
                for g in source.grants
            )
            return replace(
                source,
                context=replace(source.context, workspace_scope=frozenset(self.permission_spaces)),
                grants=grants,
            )

        monkeypatch.setattr(self.iam, "load", load)

        async def dependency_lock_port(session: Any, context: Any, manifest: Any) -> None:
            self.dependency_locks += 1
            if not self.dependencies_available:
                from gridcrew_application import InvalidMutation

                raise InvalidMutation("Explicit dependency changed at configuration commit")

        monkeypatch.setattr(
            "gridcrew_persistence.employee_activations.lock_dependency_manifest",
            dependency_lock_port,
        )
        s = self.right.candidate.receipt.snapshot
        self.employee = s.employee_id
        with self.sql.engine.begin() as db:
            db.execute(
                self.sql.schema.tables[Tenant.__tablename__].insert(),
                {"id": self.subject.tenant_id, "status": "active"},
            )
            db.execute(update(DigitalEmployee).values(business_key=s.employee.business_key))
            db.execute(update(Principal).values(display_name="合成治理身份"))
            for i, space in enumerate(self.spaces):
                db.execute(
                    self.sql.schema.tables[Workspace.__tablename__].insert(),
                    {
                        "id": space,
                        "tenant_id": self.subject.tenant_id,
                        "organization_id": s.scope.organization_id,
                        "business_key": f"governance-software-{i}",
                        "name": f"合成业务空间{i + 1}",
                        "status": "active",
                        "version": 1,
                        "created_by": self.subject.principal_id,
                        "updated_by": self.subject.principal_id,
                    },
                )
        self.workforce = WorkforceService(self.iam.authorization, SqlWorkforceStore(self.sessions))
        self.activations = SqlEmployeeActivations(self.sessions, self.iam.authorization)
        self.governance = EmployeeActivationService(
            self.iam.authorization, self.assembly, self.workforce, self.activations
        )
        for source in (self.left, self.right):
            snapshot = source.candidate.receipt.snapshot
            with self.sql.engine.begin() as db:
                table = self.sql.schema.tables[EmployeeAssemblyDraft.__tablename__]
                if db.scalar(select(table.c.id).where(table.c.id == snapshot.draft_id)) is None:
                    db.execute(
                        table.insert(),
                        {
                            "id": snapshot.draft_id,
                            "tenant_id": snapshot.scope.tenant_id,
                            "employee_id": snapshot.employee_id,
                            "organization_id": snapshot.scope.organization_id,
                        },
                    )

        async def qualification_dependencies(session: Any, snapshot: Any) -> None:
            if not self.dependencies_available:
                from gridcrew_application import InvalidMutation

                raise InvalidMutation("Explicit software dependency catalog is unavailable")

        monkeypatch.setattr(
            "gridcrew_persistence.execution._verify_current_dependencies",
            qualification_dependencies,
        )
        self.qualification = SqlExecutionFactStore(self.sessions)

    async def publish(self, *, both: bool = False) -> None:
        if both:
            left = self.left.candidate.receipt
            document = self.reader.views[self.left.run.snapshot.run_id].receipt.document
            first = RequestEmployeePublication(
                candidate_checksum=left.checksum,
                dependency_checksum=left.snapshot.dependency_checksum,
                evaluation_run_id=document.run_id,
                evaluation_result_id=document.result_id,
            )
            op = await self.service.request(
                self.subject, left.release_id, first, "governance-left-publication"
            )
            assert (await self.execute(op)).decision == "passed"
        assert (
            await self.execute(
                await self.prepare(comparison=both, key="governance-right-publication")
            )
        ).decision == "passed"

    async def activation_request(
        self,
        *,
        spaces: tuple[UUID, ...] | None = None,
        left: bool = False,
        make_default: bool = False,
    ) -> ChangeEmployeeWorkspaceActivations:
        source = self.left if left else self.right
        c = source.candidate.receipt
        inventory = await self.activations.inventory(self.subject.tenant_id, self.employee)
        assert inventory is not None
        states = {s.workspace_id: s for s in inventory.activations}
        return ChangeEmployeeWorkspaceActivations(
            release_id=c.release_id,
            candidate_checksum=c.checksum,
            dependency_checksum=c.snapshot.dependency_checksum,
            targets=tuple(
                WorkspaceActivationTarget(
                    workspace_id=w,
                    expected_revision=states[w].revision if w in states else 0,
                    expected_release_id=states[w].release_id if w in states else None,
                )
                for w in spaces or self.spaces
            ),
            make_default=make_default,
            reason="合成非敏感空间版本治理核验",
        )
