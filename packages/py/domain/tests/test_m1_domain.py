from uuid import UUID, uuid4

import pytest
from gridcrew_domain import (
    ActorType,
    ApprovalContract,
    ApprovalDecision,
    ConcurrentModification,
    EmployeeReleaseReference,
    ExternalIdentity,
    Principal,
    TaskContract,
    Tenant,
    TenantScope,
    VersionedReference,
    normalize_issuer,
)


def test_external_identity_uses_issuer_and_subject_not_email() -> None:
    principal = Principal(uuid4(), ActorType.HUMAN, "Operator")
    identity = ExternalIdentity(
        uuid4(),
        "HTTPS://ID.EXAMPLE.COM:443/realms/GridCrew/",
        "stable-subject",
        principal.id,
    )

    assert identity.issuer == "https://id.example.com/realms/GridCrew"
    assert not hasattr(identity, "email")


@pytest.mark.parametrize(
    "issuer",
    ["id.example.com", "https://user:password@id.example.com", "https://id.example.com?r=1"],
)
def test_invalid_oidc_issuers_are_rejected(issuer: str) -> None:
    with pytest.raises(ValueError):
        normalize_issuer(issuer)


def test_nil_tenant_scope_is_rejected() -> None:
    with pytest.raises(ValueError, match="nil UUID"):
        TenantScope(UUID(int=0))


def test_aggregate_mutation_requires_matching_version() -> None:
    tenant = Tenant(uuid4(), "north-grid", "North Grid")

    updated = tenant.rename("North Grid Operations", expected_version=1)

    assert updated.version == 2
    with pytest.raises(ConcurrentModification):
        updated.rename("stale", expected_version=1)


def test_task_contract_locks_an_employee_release_without_task_state() -> None:
    tenant_id = uuid4()
    employee = EmployeeReleaseReference(
        tenant_id=tenant_id,
        employee_id=uuid4(),
        release=VersionedReference(uuid4(), 3),
    )

    contract = TaskContract(
        tenant_id=tenant_id,
        task_id=uuid4(),
        employee_release=employee,
        goal="Inspect the feeder report",
        inputs={"artifact_id": str(uuid4())},
        risk_level="medium",
    )

    assert contract.employee_release.release.version == 3
    assert not hasattr(contract, "status")


def test_approval_cannot_authorize_a_rejected_decision() -> None:
    with pytest.raises(ValueError, match="approved"):
        ApprovalContract(
            tenant_id=uuid4(),
            approval_id=uuid4(),
            round=1,
            risk_level="high",
            decision=ApprovalDecision.REJECTED,
            conditions=(),
            execution_authorized=True,
        )
