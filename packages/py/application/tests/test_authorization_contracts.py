from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
    TrustedExecutionFact,
)
from gridcrew_domain import ActorType, WorkflowExecutionReference


def test_actor_context_is_bound_to_a_database_membership_and_tenant() -> None:
    tenant_id = uuid4()
    context = ActorContext(
        principal_id=uuid4(),
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        correlation_id="request-1",
        trace_id="1" * 32,
    )

    assert context.tenant_id == tenant_id
    assert not hasattr(context, "token_roles")


def test_nil_tenant_cannot_form_an_actor_context() -> None:
    with pytest.raises(ValueError, match="nil UUID"):
        ActorContext(
            principal_id=uuid4(),
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            tenant_id=UUID(int=0),
            membership_id=uuid4(),
            correlation_id="request-2",
            trace_id="2" * 32,
        )


def test_authorization_contract_defaults_to_explicit_decision() -> None:
    request = AuthorizationRequest(
        action="workspace.read",
        resource_type="workspace",
        resource_id=uuid4(),
        scope=ResourceScope(tenant_id=uuid4()),
    )
    denied = AuthorizationDecision(False, (), "no_matching_policy")

    assert request.action == "workspace.read"
    assert denied.allowed is False


def test_execution_projection_fact_retains_temporal_reference_without_task_state_machine() -> None:
    fact = TrustedExecutionFact(
        tenant_id=uuid4(),
        task_id=uuid4(),
        task_version=2,
        state="running",
        execution=WorkflowExecutionReference(
            namespace="gridcrew",
            workflow_id="task-123",
            run_id="run-456",
            workflow_type="GridCrewTaskWorkflow",
            task_queue="gridcrew-task",
        ),
        observed_at=datetime.now(UTC),
    )

    assert fact.execution.run_id == "run-456"
    assert not hasattr(fact, "advance")
