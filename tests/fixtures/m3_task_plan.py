"""Synthetic reference-only plan request for native-control tests."""

from uuid import uuid4

from gridcrew_application.agent_decisions import decision_identity
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest


def plan_request(
    inputs: ModelCallInputs,
    reference: AgentDecisionEvidenceReference | None = None,
    request_hash: str = "a" * 64,
) -> TaskAgentDecisionRequest:
    reference = reference or AgentDecisionEvidenceReference(
        evidence_id=uuid4(),
        evidence_checksum="b" * 64,
        call_id=uuid4(),
        receipt_id=uuid4(),
        identity=decision_identity(inputs),
        result="checked_candidate",
        reason_code="agent.decision.checked_candidate",
    )
    return TaskAgentDecisionRequest(
        tenant_id=inputs.context.scope.tenant_id,
        task_id=inputs.context.owner_id,
        inputs=inputs,
        cognition=CognitiveStepResult(
            invocation=ModelInvocationReference(
                call_id=reference.call_id,
                receipt_id=reference.receipt_id,
                request_hash=request_hash,
                state="candidate",
                reason_code="model.candidate",
            ),
            decision=reference,
        ),
    )
