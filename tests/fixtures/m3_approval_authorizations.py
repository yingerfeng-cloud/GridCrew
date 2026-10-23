"""Real Temporal-decision producer with software SQL, native and private-blob ports."""

from dataclasses import dataclass

import pytest
from gridcrew_application import AuthorizationService
from gridcrew_contracts import ApprovalCommandMessage, ApprovalWorkflowOutcome
from gridcrew_contracts.approval_authorizations import (
    APPROVAL_AUTHORIZATION_KIND,
    ApprovalDecisionAuthorizationDocument,
    ApprovalDecisionAuthorizationEnvelope,
    ApprovalDecisionSources,
    HumanDecision,
)
from gridcrew_persistence.models import ApprovalDecision, Evidence, TaskCommand

from tests.fixtures.m3_approval_round import ApprovalRoundFixture
from tests.fixtures.m3_approval_subject import ControlIAM


@dataclass
class ApprovalAuthorizationFixture:
    f: ApprovalRoundFixture
    command: TaskCommand
    message: ApprovalCommandMessage
    outcome: ApprovalWorkflowOutcome | None = None

    @property
    def authorization(self) -> AuthorizationService:
        return self.f.approval_store._authorization

    @property
    def iam(self) -> ControlIAM:
        return self.f.control_authorization.iam

    @property
    def decision(self) -> ApprovalDecision:
        matches = [r for r in self.f.decisions if r.command_id == self.command.command_id]
        assert len(matches) == 1
        return matches[0]

    @property
    def evidence(self) -> Evidence:
        matches = [
            r
            for r in self.f.evidence.values()
            if r.source_kind == APPROVAL_AUTHORIZATION_KIND
            and r.verification_details["command_id"] == str(self.command.command_id)
        ]
        assert len(matches) == 1
        return matches[0]

    @property
    def document(self) -> ApprovalDecisionAuthorizationDocument:
        return ApprovalDecisionAuthorizationDocument.model_validate(
            self.evidence.verification_details
        )

    @property
    def envelope(self) -> ApprovalDecisionAuthorizationEnvelope:
        return ApprovalDecisionAuthorizationEnvelope.model_validate_json(
            self.f.blobs.data[self.document.object_key]
        )

    @property
    def source(self) -> ApprovalDecisionSources:
        return self.envelope.sources

    async def produce(self) -> ApprovalWorkflowOutcome:
        result = await self.f.approval_store.decide(
            self.message,
            workflow_id=self.f.frame.child_workflow_id,
            run_id="synthetic-child-run",
        )
        assert result.phase == "completed" and result.approval_outcome is not None
        self.outcome = result.approval_outcome
        return self.outcome


async def approval_authorization_fixture(
    monkeypatch: pytest.MonkeyPatch, *, decision: HumanDecision = "approved", produce: bool = True
) -> ApprovalAuthorizationFixture:
    f = await ApprovalRoundFixture.create(monkeypatch)
    await f.open_round()
    command = f.command(decision)
    message = ApprovalCommandMessage(
        tenant_id=f.task.tenant_id,
        task_id=f.task.id,
        approval_id=f.frame.approval_id,
        command_id=command.command_id,
        round=f.frame.round,
    )
    result = ApprovalAuthorizationFixture(f, command, message)
    if produce:
        await result.produce()
    return result
