from __future__ import annotations

import hashlib
import json
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    EmployeeReleaseRecord,
    ExecutionFactService,
    ExecutionFactStore,
    InvalidMutation,
    MutationMetadata,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_domain import ActorType


class AllowAuthorization:
    def __init__(self, context: ActorContext) -> None:
        self.context = context
        self.actions: list[str] = []

    async def authorize(self, **values: object) -> tuple[ActorContext, AuthorizationDecision]:
        request = cast(AuthorizationRequest, values["request"])
        self.actions.append(request.action)
        return self.context, AuthorizationDecision(True, ("policy:1",), "policy_allow")


class Store:
    def __init__(self, records: tuple[EmployeeReleaseRecord, ...] = ()) -> None:
        self.import_values: dict[str, object] | None = None
        self.records = records

    async def list_employee_releases(self, _: UUID) -> tuple[EmployeeReleaseRecord, ...]:
        return self.records

    async def get_employee_release(self, _: UUID, __: UUID) -> EmployeeReleaseRecord | None:
        return None

    async def import_acceptance_release(self, **values: object) -> EmployeeReleaseRecord:
        self.import_values = values
        return EmployeeReleaseRecord(
            id=uuid4(),
            tenant_id=cast(ActorContext, values["context"]).tenant_id,
            employee_id=cast(UUID, values["employee_id"]),
            organization_id=uuid4(),
            owner_principal_id=uuid4(),
            release_version=cast(int, values["release_version"]),
            workflow_type=cast(str, values["workflow_type"]),
            workflow_build_id=cast(str, values["workflow_build_id"]),
            workflow_contract_version=cast(int, values["workflow_contract_version"]),
            input_schema=cast(dict[str, object], values["input_schema"]),
            output_schema=cast(dict[str, object], values["output_schema"]),
            policy_references=cast(tuple[str, ...], values["policy_references"]),
            dependency_manifest=cast(dict[str, object], values["dependency_manifest"]),
            checksum=cast(str, values["checksum"]),
            source_kind="acceptance_import",
            status="executable",
        )


def service(environment: str = "test") -> tuple[ExecutionFactService, Store]:
    tenant_id = uuid4()
    principal_id = uuid4()
    context = ActorContext(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        correlation_id="m2-unit",
        trace_id="a" * 32,
    )
    authorization = cast(AuthorizationService, AllowAuthorization(context))
    store = Store()
    return (
        ExecutionFactService(
            authorization,
            cast(ExecutionFactStore, store),
            environment=environment,
        ),
        store,
    )


def subject() -> AuthorizationSubject:
    return AuthorizationSubject(
        principal_id=uuid4(),
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=uuid4(),
        source_fingerprint="unit",
        correlation_id="m2-unit",
        trace_id="b" * 32,
    )


async def test_acceptance_import_builds_a_canonical_server_owned_release() -> None:
    execution, store = service()
    employee_id = uuid4()
    policy_id = uuid4()

    record = await execution.import_acceptance_release(
        subject(),
        employee_id=employee_id,
        release_version=1,
        policy_references=[f"{policy_id}:1", f"{policy_id}:1"],
        reason="M2 controlled fixture",
        idempotency_key="m2-import",
    )

    assert record.employee_id == employee_id
    assert record.workflow_type == "DigitalEmployeeTaskWorkflow"
    assert record.policy_references == (f"{policy_id}:1",)
    assert record.dependency_manifest == {
        "schema_version": 1,
        "skills": [],
        "models": [],
        "tools": [],
        "connectors": [],
        "status": "not_applicable",
    }
    assert store.import_values is not None
    snapshot = cast(dict[str, object], store.import_values["snapshot"])
    canonical = json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    assert record.checksum == hashlib.sha256(canonical.encode()).hexdigest()
    metadata = cast(MutationMetadata, store.import_values["metadata"])
    assert metadata.reason == "M2 controlled fixture"


async def test_acceptance_import_is_fail_closed_in_production() -> None:
    execution, store = service("production")

    with pytest.raises(AuthorizationDenied, match="disabled"):
        await execution.import_acceptance_release(
            subject(),
            employee_id=uuid4(),
            release_version=1,
            policy_references=[f"{uuid4()}:1"],
            reason="must be rejected",
            idempotency_key="production-import",
        )

    assert store.import_values is None


async def test_release_list_filters_scoped_grants_before_counting() -> None:
    tenant_id = uuid4()
    principal_id = uuid4()
    allowed_organization = uuid4()
    context = ActorContext(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        membership_id=uuid4(),
        organization_scope=frozenset({allowed_organization}),
        correlation_id="m2-scope",
        trace_id="c" * 32,
    )
    actions = ("employee_release:read",)
    conditions = {"organization": "assignment"}
    snapshot = AuthorizationSnapshot(
        context,
        (
            PolicyGrant(
                policy_id=uuid4(),
                version=1,
                effect="allow",
                actions=actions,
                conditions=conditions,
                schema_version=1,
                checksum=policy_checksum(effect="allow", actions=actions, conditions=conditions),
                scope_type=ScopeType.ORGANIZATION,
                organization_scope=context.organization_scope,
            ),
        ),
    )

    class SnapshotAuthorization:
        async def load_trusted_snapshot(self, **_: object) -> AuthorizationSnapshot:
            return snapshot

    def release(organization_id: UUID) -> EmployeeReleaseRecord:
        return EmployeeReleaseRecord(
            id=uuid4(),
            tenant_id=tenant_id,
            employee_id=uuid4(),
            organization_id=organization_id,
            owner_principal_id=uuid4(),
            release_version=1,
            workflow_type="DigitalEmployeeTaskWorkflow",
            workflow_build_id="gridcrew-m2-file-verifier-v1",
            workflow_contract_version=1,
            input_schema={},
            output_schema={},
            policy_references=(f"{uuid4()}:1",),
            dependency_manifest={"status": "not_applicable"},
            checksum="a" * 64,
            source_kind="acceptance_import",
            status="executable",
        )

    allowed = release(allowed_organization)
    outside = release(uuid4())
    store = Store((allowed, outside))
    execution = ExecutionFactService(
        cast(AuthorizationService, SnapshotAuthorization()),
        cast(ExecutionFactStore, store),
        environment="test",
    )
    scoped_subject = AuthorizationSubject(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="m2-scope",
        correlation_id="m2-scope",
        trace_id="c" * 32,
    )

    page = await execution.list_employee_releases(scoped_subject, limit=10, cursor=None)

    assert page.items == (allowed,)
    assert page.total == 1


async def test_acceptance_import_rejects_invalid_policy_reference_shape() -> None:
    execution, _ = service()

    with pytest.raises(InvalidMutation, match="policy references"):
        await execution.import_acceptance_release(
            subject(),
            employee_id=uuid4(),
            release_version=1,
            policy_references=["not-a-policy-reference"],
            reason="invalid reference",
            idempotency_key="invalid-reference",
        )
