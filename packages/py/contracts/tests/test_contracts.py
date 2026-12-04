from uuid import UUID, uuid4

import pytest
from gridcrew_contracts import (
    ApprovalConditions,
    AuditEventView,
    CreateDigitalEmployeeRequest,
    CreateOrganizationRequest,
    CreatePermissionPolicyRequest,
    CreateRoleAssignmentRequest,
    CreateServiceIdentityRequest,
    CreateTaskRequest,
    CurrentPrincipal,
    DigitalEmployeeView,
    ErrorBody,
    ErrorEnvelope,
    EventEnvelope,
    PrepareTaskActivityResult,
    ServiceIdentityView,
    SmokeRequest,
    SubmitApprovalDecisionRequest,
    SubmitInputRevisionRequest,
    TenantAccess,
    UpdateOrganizationRequest,
    approval_subject_digest,
)
from pydantic import ValidationError


def test_error_envelope_uses_gridcrew_code() -> None:
    envelope = ErrorEnvelope(
        error=ErrorBody(
            code="GC-API-404",
            message="Not found",
            correlation_id="correlation",
            trace_id="trace",
        )
    )

    assert envelope.model_dump()["error"]["details"] == {}


def test_error_envelope_rejects_unscoped_code() -> None:
    with pytest.raises(ValidationError):
        ErrorBody(code="UNKNOWN", message="bad", correlation_id="c", trace_id="t")


def test_smoke_request_rejects_unbounded_retry_demo() -> None:
    with pytest.raises(ValidationError):
        SmokeRequest(request_id=uuid4(), fail_tool_attempts=6)


def test_current_principal_contract_keeps_tenant_selection_explicit() -> None:
    tenant_id = uuid4()
    principal = CurrentPrincipal(
        principal_id=uuid4(),
        actor_type="human",
        display_name="Local member",
        selected_tenant_id=tenant_id,
        tenants=[TenantAccess(tenant_id=tenant_id, business_key="local", name="Local")],
        csrf_token="opaque-csrf",
    )

    assert principal.selected_tenant_id == principal.tenants[0].tenant_id


def test_platform_create_contract_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        CreateOrganizationRequest.model_validate(
            {
                "business_key": "operations",
                "name": "Operations",
                "tenant_id": uuid4(),
            }
        )


def test_platform_update_contract_requires_positive_expected_version() -> None:
    with pytest.raises(ValidationError):
        UpdateOrganizationRequest(expected_version=0, name="Operations")


def test_service_identity_create_contract_rejects_authority_fields() -> None:
    with pytest.raises(ValidationError):
        CreateServiceIdentityRequest.model_validate(
            {
                "external_subject": "dispatcher",
                "business_key": "dispatcher",
                "display_name": "Dispatcher",
                "credential_ref": "vault://gridcrew/dispatcher",
                "purpose": "Dispatch approved work",
                "issuer": "https://attacker.example/issuer",
                "tenant_id": uuid4(),
            }
        )


def test_service_identity_response_never_exposes_credentials() -> None:
    schema = ServiceIdentityView.model_json_schema()

    assert "credential_ref" not in schema["properties"]


def test_permission_policy_changes_require_an_audit_reason() -> None:
    with pytest.raises(ValidationError):
        CreatePermissionPolicyRequest.model_validate(
            {
                "business_key": "observer",
                "effect": "allow",
                "actions": ["workspace:read"],
            }
        )


def test_role_assignment_contract_rejects_client_tenant() -> None:
    with pytest.raises(ValidationError):
        CreateRoleAssignmentRequest.model_validate(
            {
                "principal_id": uuid4(),
                "role_id": uuid4(),
                "scope_type": "tenant",
                "tenant_id": uuid4(),
                "reason": "Attempt to choose an authority tenant",
            }
        )


def test_digital_employee_create_contract_rejects_runtime_authority_fields() -> None:
    with pytest.raises(ValidationError):
        CreateDigitalEmployeeRequest.model_validate(
            {
                "business_key": "dispatcher-01",
                "display_name": "Dispatcher 01",
                "owner_principal_id": uuid4(),
                "position_id": uuid4(),
                "reason": "Create a governed employee",
                "active_release_id": uuid4(),
                "role_id": uuid4(),
                "tenant_id": uuid4(),
            }
        )


def test_digital_employee_response_exposes_no_embedded_role() -> None:
    properties = DigitalEmployeeView.model_json_schema()["properties"]

    assert "role_id" not in properties
    assert properties["active_release_id"]["anyOf"][1]["type"] == "null"


def test_audit_event_contract_has_no_raw_secret_or_content_fields() -> None:
    properties = set(AuditEventView.model_json_schema()["properties"])

    assert properties.isdisjoint(
        {"credential_ref", "password", "token", "file_content", "connection_string"}
    )


@pytest.fixture
def system_event() -> dict[str, object]:
    return {
        "event_id": str(uuid4()),
        "event_type": "gridcrew.platform.smoke.completed",
        "schema_version": 1,
        "tenant_id": None,
        "organization_id": None,
        "workspace_id": None,
        "actor_id": None,
        "actor_type": "system",
        "occurred_at": "2026-09-20T00:00:00Z",
        "correlation_id": "correlation",
        "causation_id": None,
        "trace_id": "00000000000000000000000000000001",
        "idempotency_key": "smoke-request-1",
        "producer": "gridcrew-api",
        "payload": {},
    }


def test_event_envelope_requires_every_frozen_catalog_field(
    system_event: dict[str, object],
) -> None:
    required = set(EventEnvelope.model_json_schema()["required"])
    assert set(system_event) <= required


def test_event_envelope_round_trips_explicit_system_scope(system_event: dict[str, object]) -> None:
    envelope = EventEnvelope.model_validate(system_event)

    assert envelope.model_dump(mode="json") == system_event


def test_event_envelope_rejects_noncanonical_version_name(system_event: dict[str, object]) -> None:
    system_event["event_version"] = system_event.pop("schema_version")

    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(system_event)


def test_s3_approval_conditions_are_fixed_and_machine_verifiable() -> None:
    valid = SubmitApprovalDecisionRequest(
        command_id=uuid4(),
        decision="conditionally_approved",
        conditions=ApprovalConditions(max_output_bytes=2048),
        reason="Approve only the bounded result",
    )
    assert valid.conditions is not None
    assert valid.conditions.max_output_bytes == 2048
    with pytest.raises(ValidationError):
        SubmitApprovalDecisionRequest.model_validate(
            {
                "command_id": str(uuid4()),
                "decision": "conditionally_approved",
                "conditions": {"free_text": "looks fine"},
                "reason": "Unverifiable condition",
            }
        )
    with pytest.raises(ValidationError):
        SubmitApprovalDecisionRequest(
            command_id=uuid4(),
            decision="approved",
            conditions=ApprovalConditions(max_output_bytes=2048),
            reason="Conditions cannot hide under unconditional approval",
        )


def test_s3_input_contract_rejects_authority_and_unbounded_values() -> None:
    with pytest.raises(ValidationError):
        SubmitInputRevisionRequest.model_validate(
            {
                "command_id": str(uuid4()),
                "values": {"review_context": "Valid context", "execution_authorized": True},
                "reason": "Attempt to bypass approval",
            }
        )
    with pytest.raises(ValidationError):
        SubmitInputRevisionRequest.model_validate(
            {
                "command_id": str(uuid4()),
                "values": {"review_context": "x" * 513},
                "reason": "Oversized input",
            }
        )


def test_s3_prepare_result_decodes_s2_history_without_new_branch() -> None:
    result = PrepareTaskActivityResult.model_validate(
        {
            "task_id": str(uuid4()),
            "input_digest": "a" * 64,
            "employee_release_checksum": "b" * 64,
            "input_count": 1,
        }
    )
    assert result.review_context_required is False
    assert result.approval_required is False


def test_s3_task_create_never_accepts_client_requester_identity() -> None:
    with pytest.raises(ValidationError):
        CreateTaskRequest.model_validate(
            {
                "business_key": "s3-spoof",
                "workspace_id": str(uuid4()),
                "employee_release_id": str(uuid4()),
                "goal": "Verify bytes",
                "risk_level": "low",
                "artifact_id": str(uuid4()),
                "artifact_version": 1,
                "expected_checksum": "a" * 64,
                "requester_principal_id": str(uuid4()),
                "reason": "Attempt to choose requester",
            }
        )


def test_approval_subject_digest_changes_with_round_or_input_revision() -> None:
    tenant_id, task_id, revision_id = uuid4(), uuid4(), uuid4()

    def digest(
        *,
        round: int = 1,
        revision: UUID | None = None,
        input_digest: str = "a" * 64,
        output_checksum: str = "c" * 64,
    ) -> str:
        return approval_subject_digest(
            tenant_id=tenant_id,
            task_id=task_id,
            round=round,
            input_digest=input_digest,
            input_revision_id=revision,
            source_checksum="b" * 64,
            output_checksum=output_checksum,
            output_size_bytes=120,
        )

    first = digest()
    assert first != digest(round=2)
    assert first != digest(revision=revision_id, input_digest="d" * 64)
    assert first != digest(output_checksum="e" * 64)
