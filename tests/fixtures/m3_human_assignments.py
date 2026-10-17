"""Real run/identity/assignment code; transaction, IAM and directory boundaries are doubles."""

from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationService,
    IdentityService,
    IdentityStore,
)
from gridcrew_application.identity import PrincipalRecord
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment

from tests.fixtures.m3_evaluation_queries import EvaluationQueryFixture
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


class HumanAssignmentFixture(EvaluationRunSqlFixture):
    def __init__(self) -> None:
        super().__init__()
        self.primary, self.escalation = uuid4(), uuid4()
        self.people = {
            identity: PrincipalRecord(
                identity,
                "human",
                f"Synthetic human {index}",
                "active",
                1,
                "active",
                1,
            )
            for index, identity in enumerate((self.primary, self.escalation))
        }
        self.denied_human_actions: set[tuple[UUID, str]] = set()
        self.revoke_person_at_flush: int | None = None
        self.identity = IdentityService(cast(AuthorizationService, self), cast(IdentityStore, self))
        self.human_validator = TaskHumanAssignmentValidator(
            cast(AuthorizationService, self), self.identity
        )
        self.authority.human_assignments = self.human_validator
        self.assignment = TaskAgentHumanAssignment(
            approver_principal_id=self.primary,
            escalation_principal_id=self.escalation,
        )
        self.request_run = self.request_run.model_copy(update={"human_approval": self.assignment})

    async def get_principal(self, tenant: UUID, identity: UUID) -> PrincipalRecord | None:
        return self.people.get(identity) if tenant == self.subject.tenant_id else None

    async def authorize(self, **values: Any) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await super().authorize(**values)
        if (values["principal_id"], values["request"].action) in self.denied_human_actions:
            decision = replace(decision, allowed=False)
        return context, decision

    async def flush(self) -> None:
        await super().flush()
        if self.revoke_person_at_flush == self.flushes:
            self.people[self.primary] = replace(
                self.people[self.primary], status="disabled", version=2
            )


class HumanAssignmentQueryFixture(HumanAssignmentFixture, EvaluationQueryFixture):
    """Compose the real query service and human validator over the same explicit double."""
