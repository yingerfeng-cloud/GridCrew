from __future__ import annotations

from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    EmployeeReleaseRecord,
    ExecutionFactService,
    ExecutionFactStore,
    InvalidMutation,
)
from gridcrew_application.execution import QualifiedReleaseRecord
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope
from gridcrew_domain.release_use import ReleasePurpose, ReleaseQualificationFacts


class Authorization:
    def __init__(self, subject: AuthorizationSubject) -> None:
        self.subject = subject
        self.allowed = True
        self.scopes: list[object] = []

    async def authorize(self, **values: object) -> tuple[ActorContext, AuthorizationDecision]:
        self.scopes.append(values["request"])
        return ActorContext(
            self.subject.principal_id,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            self.subject.tenant_id,
            uuid4(),
            correlation_id="unit",
            trace_id="a" * 32,
        ), AuthorizationDecision(self.allowed, (), "test")


class Store:
    def __init__(self, record: EmployeeReleaseRecord, facts: ReleaseQualificationFacts) -> None:
        self.record = record
        self.facts = facts
        self.qualified_reads = 0

    async def get_employee_release(
        self, tenant_id: object, release_id: object
    ) -> EmployeeReleaseRecord:
        return self.record

    async def get_release_qualification(
        self, *args: object, **kwargs: object
    ) -> QualifiedReleaseRecord:
        self.qualified_reads += 1
        return QualifiedReleaseRecord(self.record, self.facts, None)


def setup(
    environment: str = "test",
) -> tuple[ExecutionFactService, Store, Authorization, AuthorizationSubject]:
    tenant, employee, org, workspace, principal, release = (uuid4() for _ in range(6))
    subject = AuthorizationSubject(
        principal,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        "test",
        "unit",
        "a" * 32,
    )
    record = EmployeeReleaseRecord(
        release,
        tenant,
        employee,
        org,
        principal,
        1,
        "DigitalEmployeeTaskWorkflow",
        "gridcrew-m2-file-verifier-v1",
        1,
        {},
        {},
        (),
        {},
        "a" * 64,
        "acceptance_import",
        "executable",
    )
    facts = ReleaseQualificationFacts(
        AssetScope(tenant, org),
        release,
        employee,
        "a" * 64,
        "acceptance_import",
        "executable",
        False,
        None,
        None,
        None,
        workspace,
    )
    store, auth = Store(record, facts), Authorization(subject)
    service = ExecutionFactService(
        cast(AuthorizationService, auth), cast(ExecutionFactStore, store), environment=environment
    )
    return service, store, auth, subject


async def resolve(
    service: ExecutionFactService,
    store: Store,
    subject: AuthorizationSubject,
    purpose: ReleasePurpose,
) -> EmployeeReleaseRecord:
    return await service.resolve_employee_release(
        subject,
        store.record.id,
        employee_id=store.record.employee_id,
        purpose=purpose,
        organization_id=store.record.organization_id,
        workspace_id=store.facts.activated_workspace_id,
        evaluation_context_id=None,
    )


async def test_legacy_resolution_keeps_explicit_controlled_acceptance() -> None:
    service, store, auth, subject = setup()
    assert await resolve(service, store, subject, ReleasePurpose.ACCEPTANCE) == store.record
    assert store.qualified_reads == 1 and len(auth.scopes) == 2


@pytest.mark.parametrize("purpose", [ReleasePurpose.FORMAL, ReleasePurpose.EVALUATION])
async def test_qualification_cannot_promote_import(purpose: ReleasePurpose) -> None:
    service, store, _, subject = setup()
    store.facts = replace(store.facts, published=True)
    with pytest.raises(AuthorizationDenied):
        await resolve(service, store, subject, purpose)


async def test_production_and_denied_read_never_resolve_an_accepted_release() -> None:
    service, store, auth, subject = setup("production")
    with pytest.raises(AuthorizationDenied):
        await resolve(service, store, subject, ReleasePurpose.ACCEPTANCE)
    store.qualified_reads = 0
    auth.allowed = False
    with pytest.raises(AuthorizationDenied):
        await resolve(service, store, subject, ReleasePurpose.ACCEPTANCE)
    assert store.qualified_reads == 0


async def test_concurrent_status_change_cannot_reuse_read_qualification() -> None:
    service, store, _, subject = setup()
    original = store.get_release_qualification

    async def changed(*args: object, **kwargs: object) -> QualifiedReleaseRecord:
        result = await original(*args, **kwargs)
        return replace(
            result,
            record=replace(result.record, status="revoked"),
            facts=replace(result.facts, status="revoked"),
        )

    store.get_release_qualification = changed  # type: ignore[method-assign]
    with pytest.raises(InvalidMutation, match="changed"):
        await resolve(service, store, subject, ReleasePurpose.ACCEPTANCE)


def test_qualification_record_cannot_widen_employee_scope() -> None:
    _, store, _, _ = setup()
    with pytest.raises(ValueError, match="facts differ"):
        QualifiedReleaseRecord(
            store.record, replace(store.facts, scope=AssetScope(store.record.tenant_id)), None
        )
