"""Formal Schedule software SQL/IAM ports; no native Schedule or PostgreSQL claim."""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from gridcrew_application.formal_schedules import FormalScheduleService
from gridcrew_application.policy import policy_checksum
from gridcrew_contracts.formal_schedules import CreateFormalScheduleRequest
from gridcrew_contracts.schedules import IntervalScheduleTiming, ScheduleSpecInput
from gridcrew_persistence.formal_schedules import SqlFormalSchedules
from gridcrew_persistence.models import (
    Principal,
    ServiceIdentity,
    TenantMembership,
    WorkspaceMembership,
)

from tests.fixtures.m3_formal_tasks import FormalSessionPort, FormalSqlPort, FormalTaskFixture


class ScheduleSessionPort(FormalSessionPort):
    def add_all(self, rows: Any) -> None:
        self.session.add_all(rows)


class ScheduleSqlPort(FormalSqlPort):
    def __call__(self) -> ScheduleSessionPort:
        return ScheduleSessionPort(self)


class FormalScheduleFixture(FormalTaskFixture):
    def __init__(self, monkeypatch: Any) -> None:
        monkeypatch.setattr("tests.fixtures.m3_formal_tasks.FormalSqlPort", ScheduleSqlPort)
        super().__init__(monkeypatch)
        self.scheduler = uuid4()
        self.denied_by_actor: dict[Any, set[str]] = {}
        original = self.iam.load

        async def load(**args: Any) -> Any:
            permissions = await original(**args)
            if permissions is None:
                return None
            actions = tuple(
                a
                for a in (*permissions.grants[0].actions, "schedule:manage", "schedule:read")
                if a not in self.denied_by_actor.get(args["principal_id"], set())
                and a not in self.denied_actions
            )
            grants = tuple(
                replace(
                    g,
                    actions=actions,
                    checksum=policy_checksum(
                        effect=g.effect, actions=actions, conditions=g.conditions
                    ),
                )
                for g in permissions.grants
            )
            return replace(permissions, grants=grants)

        monkeypatch.setattr(self.iam, "load", load)

        async def dependencies(session: Any, context: Any, manifest: Any) -> None:
            from gridcrew_application import InvalidMutation

            self.dependency_locks += 1
            if not self.dependencies_available:
                raise InvalidMutation("Explicit Schedule dependency source changed")

        monkeypatch.setattr(
            "gridcrew_persistence.formal_schedules.lock_dependency_manifest", dependencies
        )
        now = datetime.now(UTC)
        with self.sql.engine.begin() as db:
            for model, values in (
                (
                    Principal,
                    {
                        "id": self.scheduler,
                        "actor_type": "service",
                        "status": "active",
                        "display_name": "独立合成 Schedule 服务身份",
                        "version": 1,
                    },
                ),
                (
                    TenantMembership,
                    {
                        "id": uuid4(),
                        "tenant_id": self.subject.tenant_id,
                        "principal_id": self.scheduler,
                        "status": "active",
                        "version": 1,
                    },
                ),
                (
                    ServiceIdentity,
                    {
                        "id": uuid4(),
                        "tenant_id": self.subject.tenant_id,
                        "principal_id": self.scheduler,
                        "status": "active",
                        "version": 1,
                    },
                ),
                (
                    WorkspaceMembership,
                    {
                        "id": uuid4(),
                        "tenant_id": self.subject.tenant_id,
                        "workspace_id": self.spaces[0],
                        "principal_id": self.scheduler,
                        "status": "active",
                        "version": 1,
                        "joined_at": now,
                    },
                ),
            ):
                table = self.sql.schema.tables[model.__tablename__]
                db.execute(table.insert(), {k: v for k, v in values.items() if k in table.c})
        self.schedule_store = SqlFormalSchedules(self.sessions, self.iam.authorization)
        self.schedules = FormalScheduleService(self.formal, self.schedule_store)

    async def schedule_request(self) -> CreateFormalScheduleRequest:
        return CreateFormalScheduleRequest(
            service_principal_id=self.scheduler,
            spec=ScheduleSpecInput(
                timing=IntervalScheduleTiming(every_seconds=300), time_zone="Asia/Shanghai"
            ),
            task=await self.formal_request(key="formal-schedule"),
        )
