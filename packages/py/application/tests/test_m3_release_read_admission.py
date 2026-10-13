"""Public release read admission; candidate execution qualification remains a separate purpose."""

from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationSnapshot,
    AuthorizationSubject,
    EmployeeReleaseRecord,
    ExecutionFactService,
    ExecutionFactStore,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.policy import AuthorizationService
from gridcrew_contracts.execution import EmployeeReleaseView
from gridcrew_domain import ActorType


class Auth:
    def __init__(self, snapshot: AuthorizationSnapshot) -> None:
        self.snapshot = snapshot

    async def load_trusted_snapshot(self, **_: object) -> AuthorizationSnapshot:
        return self.snapshot

    async def authorize(self, **_: object) -> tuple[ActorContext, AuthorizationDecision]:
        return self.snapshot.context, AuthorizationDecision(True, (), "unit")


class Store:
    def __init__(self, records: tuple[EmployeeReleaseRecord, ...]) -> None:
        self.records = records

    async def list_employee_releases(self, _: UUID) -> tuple[EmployeeReleaseRecord, ...]:
        return self.records

    async def get_employee_release(self, _: UUID, identity: UUID) -> EmployeeReleaseRecord | None:
        return next((v for v in self.records if v.id == identity), None)


class Admission:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    async def authorize_candidate_read(self, _: AuthorizationSubject, __: UUID) -> None:
        if not self.allowed:
            raise AuthorizationDenied("candidate dependencies denied")


@pytest.mark.parametrize("admission", [None, False, True])
async def test_legacy_reads_survive_while_assembly_rows_require_additional_admission(
    admission: bool | None,
) -> None:
    tenant, employee, owner = uuid4(), uuid4(), uuid4()
    context = ActorContext(
        owner,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        uuid4(),
        correlation_id="unit",
        trace_id="a" * 32,
    )
    actions = ("employee_release:read",)
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        {},
        1,
        policy_checksum(effect="allow", actions=actions, conditions={}),
        ScopeType.TENANT,
    )

    def row(kind: str, version: int) -> EmployeeReleaseRecord:
        return EmployeeReleaseRecord(
            uuid4(),
            tenant,
            employee,
            uuid4(),
            owner,
            version,
            "DigitalEmployeeTaskWorkflow"
            if kind == "acceptance_import"
            else "FutureRegisteredAgentWorkflow",
            "fixed-build",
            1,
            {},
            {},
            (),
            {},
            "a" * 64,
            kind,
            "executable",
        )

    legacy, assembly = row("acceptance_import", 1), row("assembly", 2)
    service = ExecutionFactService(
        cast(AuthorizationService, Auth(AuthorizationSnapshot(context, (grant,)))),
        cast(ExecutionFactStore, Store((legacy, assembly))),
        environment="test",
        assembly_reader=None if admission is None else Admission(admission),
    )
    subject = AuthorizationSubject(
        owner, context.actor_type, context.authentication_method, tenant, "unit", "unit", "a" * 32
    )
    page = await service.list_employee_releases(subject, limit=10, cursor=None)
    assert page.items == ((legacy, assembly) if admission is True else (legacy,))
    assert await service.get_employee_release(subject, legacy.id) == legacy
    if admission is True:
        assert await service.get_employee_release(subject, assembly.id) == assembly
        parsed = EmployeeReleaseView.model_validate(
            {
                "id": assembly.id,
                "tenant_id": tenant,
                "employee_id": employee,
                "release_version": 2,
                "workflow_type": assembly.workflow_type,
                "workflow_build_id": assembly.workflow_build_id,
                "workflow_contract_version": 1,
                "input_schema": {},
                "output_schema": {},
                "policy_references": [],
                "dependency_manifest": {},
                "checksum": assembly.checksum,
                "source_kind": "assembly",
                "status": "executable",
            }
        )
        assert parsed.source_kind == "assembly"
    else:
        with pytest.raises(AuthorizationDenied):
            await service.get_employee_release(subject, assembly.id)
