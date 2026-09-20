from uuid import uuid4

import pytest
from gridcrew_contracts import (
    AuditEventView,
    CreateDigitalEmployeeRequest,
    CreateOrganizationRequest,
    CreatePermissionPolicyRequest,
    CreateRoleAssignmentRequest,
    CreateServiceIdentityRequest,
    CurrentPrincipal,
    DigitalEmployeeView,
    ErrorBody,
    ErrorEnvelope,
    EventEnvelope,
    ServiceIdentityView,
    SmokeRequest,
    TenantAccess,
    UpdateOrganizationRequest,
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
