"""Current authority port tests using synthetic SQL/IAM doubles, not runtime acceptance."""

from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
)
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_contracts.model_calibration import CalibrationPlan
from gridcrew_domain import ActorType
from gridcrew_persistence.model_calibration_admission import CalibrationAuthority
from gridcrew_persistence.models import DigitalEmployee, EmployeeRelease, Position, Workspace
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_calibration import plan


class Authorization:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.denied: set[UUID] = set()

    async def authorize(self, **values: Any) -> tuple[ActorContext | None, AuthorizationDecision]:
        self.calls.append(values)
        allowed = values["principal_id"] not in self.denied
        context = ActorContext(
            values["principal_id"],
            values["actor_type"],
            values["authentication_method"],
            values["tenant_id"],
            uuid4(),
            policy_versions=("software-current-policy",),
            correlation_id="software",
            trace_id="software",
        )
        return (context if allowed else None), AuthorizationDecision(
            allowed, ("software-current-policy",), "software"
        )


class Session:
    def __init__(self, p: CalibrationPlan) -> None:
        self.plan = p
        self.owner = uuid4()
        self.position = Position(
            id=uuid4(), tenant_id=p.tenant_id, organization_id=p.organization_id, status="active"
        )
        self.employee = DigitalEmployee(
            id=uuid4(),
            tenant_id=p.tenant_id,
            position_id=self.position.id,
            owner_principal_id=self.owner,
            status="active",
        )

    async def scalar(self, query: Any) -> object:
        model = query.column_descriptions[0]["entity"]
        if model is Workspace:
            return Workspace(
                id=self.plan.workspace_id,
                tenant_id=self.plan.tenant_id,
                organization_id=self.plan.organization_id,
                status="active",
            )
        if model is EmployeeRelease:
            return EmployeeRelease(
                id=query.compile().params["id_1"],
                tenant_id=self.plan.tenant_id,
                digital_employee_id=self.employee.id,
                status="executable",
            )
        if model is DigitalEmployee:
            return self.employee
        if model is Position:
            return self.position
        raise AssertionError("unexpected synthetic admission query")


def authority(p: CalibrationPlan, auth: Authorization) -> CalibrationAuthority:
    def subject(identity: UUID) -> AuthorizationSubject:
        return AuthorizationSubject(
            identity,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            p.tenant_id,
            "software",
            "software",
            "software",
        )

    return CalibrationAuthority(
        cast(AuthorizationService, auth),
        CalibrationSwitch(True, p.run_id, p.checksum),
        subject(p.executor_principal_id),
        subject(p.collector_principal_id),
        environment="test",
    )


async def test_authority_uses_current_scopes_independent_identities_and_actual_release_owner() -> (
    None
):
    p = plan()
    auth, session = Authorization(), Session(p)
    grant = await authority(p, auth).require(cast(AsyncSession, session), p)
    assert (
        grant.requester.principal_id,
        grant.executor.principal_id,
        grant.collector.principal_id,
    ) == (
        p.requester_principal_id,
        p.executor_principal_id,
        p.collector_principal_id,
    )
    assert len(auth.calls) == 13
    for call in auth.calls:
        scope = call["request"].scope
        assert (scope.tenant_id, scope.organization_id, scope.workspace_id) == (
            p.tenant_id,
            p.organization_id,
            p.workspace_id,
        )
        if call["request"].action == "employee_release:read":
            assert call["resource"].owner_principal_id == session.owner
            assert call["resource"].owner_principal_id != p.requester_principal_id


@pytest.mark.parametrize(
    "identity", ["requester_principal_id", "executor_principal_id", "collector_principal_id"]
)
async def test_revocation_rejects_current_send_admission(identity: str) -> None:
    p = plan()
    auth = Authorization()
    auth.denied.add(getattr(p, identity))
    with pytest.raises(AuthorizationDenied):
        await authority(p, auth).require(cast(AsyncSession, Session(p)), p)


async def test_cross_organization_release_association_is_rejected() -> None:
    p = plan()
    session = Session(p)
    session.position.organization_id = uuid4()
    with pytest.raises(AuthorizationDenied, match="organization"):
        await authority(p, Authorization()).require(cast(AsyncSession, session), p)


async def test_late_capture_requires_only_current_collector() -> None:
    p = plan()
    auth = Authorization()
    auth.denied.add(p.requester_principal_id)
    service = authority(p, auth)
    context = await service.capture(p)
    assert context.principal_id == p.collector_principal_id
    assert len(auth.calls) == 2 and all(
        c["principal_id"] == p.collector_principal_id for c in auth.calls
    )
    auth.denied.add(p.collector_principal_id)
    with pytest.raises(AuthorizationDenied):
        await service.capture(p)
