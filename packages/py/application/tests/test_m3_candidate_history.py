"""History permission/pin software checks; no native SQL or deployment proof."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from typing import ClassVar, cast
from uuid import UUID

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSnapshot,
    AuthorizationSubject,
    InvalidCursor,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.employee_assembly import (
    AssemblyCandidateHeader,
    AssemblyDraftService,
    AssemblyDraftStore,
    AssemblyEmployeeSource,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog, ResolvedDependency
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    assembly_bytes,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, AssetVersionReference, DependencyDescriptor

from tests.fixtures.m3_assembly_snapshot import snapshot


def history(version: int = 2) -> AssemblyCandidateHistoryView:
    body = snapshot()
    body["release_version"] = version
    parsed = AssembledReleaseSnapshot.model_validate(body)
    return AssemblyCandidateHistoryView(
        receipt=AssemblyCandidateView(
            release_id=UUID(int=100 + version),
            snapshot=parsed,
            checksum=hashlib.sha256(assembly_bytes(parsed.model_dump(mode="json"))).hexdigest(),
            evaluation_context_id=UUID(int=201),
            evaluation_principal_id=UUID(int=202),
            evaluation_workspace_id=UUID(int=203),
        ),
        status="executable",
        assembled_at=datetime.now(UTC),
        assembled_by=UUID(int=6),
        revoked_at=None,
        publication_id=None,
        published_at=None,
        evaluation_gate_id=None,
        evaluation_gate_decision=None,
    )


class Store:
    def __init__(self) -> None:
        self.rows: tuple[AssemblyCandidateHistoryView, ...] = (history(3), history(2))
        self.body_reads = 0
        self.owner = UUID(int=6)
        self.historical_org = UUID(int=2)
        base = self.rows[0].receipt.snapshot
        self.source = AssemblyEmployeeSource(
            AssetScope(UUID(int=1), UUID(int=2)),
            base.employee,
            1,
            base.content.position,
            "active",
            "active",
        )

    async def employee_source(self, _: UUID, __: UUID) -> AssemblyEmployeeSource:
        return replace(
            self.source,
            identity=self.source.identity.model_copy(update={"owner_principal_id": self.owner}),
        )

    async def candidate_headers(self, _: UUID, __: UUID) -> tuple[AssemblyCandidateHeader, ...]:
        return tuple(
            AssemblyCandidateHeader(
                v.receipt.release_id,
                v.receipt.snapshot.employee_id,
                AssetScope(UUID(int=1), self.historical_org),
                self.owner,
                v.receipt.snapshot.release_version,
                v.status,
            )
            for v in self.rows
        )

    async def candidate_header(
        self, tenant: UUID, identity: UUID
    ) -> AssemblyCandidateHeader | None:
        return next(
            (
                v
                for v in await self.candidate_headers(tenant, UUID(int=3))
                if v.release_id == identity
            ),
            None,
        )

    async def candidate_history(
        self, _: UUID, identity: UUID
    ) -> AssemblyCandidateHistoryView | None:
        self.body_reads += 1
        return next((v for v in self.rows if v.receipt.release_id == identity), None)


class Reader:
    def __init__(self, value: AuthorizationSnapshot) -> None:
        self.value = value

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return self.value


class Audit:
    async def record_denial(self, **_: object) -> None:
        pass


class Service(AssemblyDraftService):
    async def _references(self, *_: object, **__: object) -> None:
        pass  # Root reference authoring is covered separately; this suite tests history boundaries.


def setup(monkeypatch: pytest.MonkeyPatch) -> tuple[Service, Store, AuthorizationSubject]:
    store = Store()
    context = ActorContext(
        UUID(int=6),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        UUID(int=1),
        UUID(int=10),
        organization_scope=frozenset({UUID(int=2)}),
        correlation_id="unit",
        trace_id="a" * 32,
    )
    actions = (Action.EMPLOYEE_ASSEMBLY_READ.value, Action.EMPLOYEE_RELEASE_READ.value)
    conditions = {"resource_owner": "actor"}
    grant = PolicyGrant(
        UUID(int=50),
        1,
        "allow",
        actions,
        conditions,
        1,
        policy_checksum(effect="allow", actions=actions, conditions=conditions),
        ScopeType.ORGANIZATION,
        organization_scope=context.organization_scope,
    )
    auth = AuthorizationService(
        cast(AuthorizationReader, Reader(AuthorizationSnapshot(context, (grant,)))),
        cast(SecurityAuditWriter, Audit()),
    )
    service = Service(
        auth,
        cast(AssemblyDraftStore, store),
        cast(RegistryService, object()),
        cast(RuntimePolicyService, object()),
        DeploymentCatalog(()),
    )
    monkeypatch.setattr(
        "gridcrew_application.assembly_candidates._Dependencies", HistoryDependencies
    )
    subject = AuthorizationSubject(
        context.principal_id,
        context.actor_type,
        context.authentication_method,
        context.tenant_id,
        "unit",
        "unit",
        "a" * 32,
    )
    return service, store, subject


class HistoryDependencies:
    denied = False
    visited: ClassVar[list[AssetVersionReference]] = []

    def __init__(self, *_: object, **__: object) -> None:
        pass

    async def load_authorized(self, ref: AssetVersionReference) -> ResolvedDependency:
        if self.denied:
            raise AuthorizationDenied("dependency revoked")
        self.visited.append(ref)
        node = next(
            v
            for v in history().receipt.snapshot.dependency_manifest.nodes
            if v.descriptor.reference.object_id == ref.object_id
        )
        dep = node.descriptor
        return ResolvedDependency(
            DependencyDescriptor(
                asset_reference_from_contract(dep.reference),
                dep.binding_id,
                dep.implementation_digest,
                dep.input_schema_checksum,
                dep.output_schema_checksum,
            )
        )


@pytest.fixture(autouse=True)
def reset_dependency_reader() -> None:
    HistoryDependencies.denied = False
    HistoryDependencies.visited = []


async def test_history_keeps_all_pins_even_when_binding_is_not_in_current_deployment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, store, subject = setup(monkeypatch)
    result = await service.get_candidate_history(subject, store.rows[0].receipt.release_id)
    assert result == store.rows[0]
    assert len(HistoryDependencies.visited) == len(
        result.receipt.snapshot.dependency_manifest.nodes
    )
    assert result.receipt.snapshot.draft_revision == 1 and result.evaluation_service == "not_ready"


@pytest.mark.parametrize("damage", ["owner", "organization"])
async def test_current_owner_and_historical_scope_authorization_precede_body_read(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    service, store, subject = setup(monkeypatch)
    if damage == "owner":
        store.owner = UUID(int=7)
    else:
        store.historical_org = UUID(int=8)
    with pytest.raises(AuthorizationDenied):
        await service.get_candidate_history(subject, store.rows[0].receipt.release_id)
    assert store.body_reads == 0


async def test_revoked_dependency_hides_history_before_counting_and_blocks_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, store, subject = setup(monkeypatch)
    HistoryDependencies.denied = True
    page = await service.list_candidate_history(subject, UUID(int=3), limit=10, cursor=None)
    assert page.items == () and page.total == 0 and page.next_cursor is None
    with pytest.raises(AuthorizationDenied):
        await service.get_candidate_history(subject, store.rows[0].receipt.release_id)


async def test_history_cursor_is_bound_to_actor_employee_and_remaining_readable_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, store, subject = setup(monkeypatch)
    first = await service.list_candidate_history(subject, UUID(int=3), limit=1, cursor=None)
    second = await service.list_candidate_history(
        subject, UUID(int=3), limit=1, cursor=first.next_cursor
    )
    assert first.total == 2 and second.items[0].receipt.snapshot.release_version == 2
    changed = replace(subject, principal_id=UUID(int=99))
    with pytest.raises(InvalidCursor):
        await service.list_candidate_history(
            changed, UUID(int=3), limit=1, cursor=first.next_cursor
        )
    store.rows = (store.rows[1],)
    with pytest.raises(InvalidCursor):
        await service.list_candidate_history(
            subject, UUID(int=3), limit=1, cursor=first.next_cursor
        )
