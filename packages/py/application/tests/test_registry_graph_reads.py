"""Real Registry/authorization composition with explicit in-memory storage, no execution proof."""

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    ResourceNotFound,
)
from gridcrew_application.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    ScopeType,
)
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.policy import (
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    policy_checksum,
)
from gridcrew_application.registry import (
    RegistryObjectRecord,
    RegistryService,
    RegistrySnapshotInvalid,
    RegistryStore,
    version_from_snapshot,
)
from gridcrew_application.registry_resolution import DeploymentCatalog, ResolvedDependency
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    AssetVersionReference,
    payload_checksum,
)
from gridcrew_domain.registry import (
    DeploymentBinding,
    RegistryDefinition,
    RegistryVersion,
    canonical_object,
)

from tests.fixtures.m3_agent_decisions import DecisionFixture


class CurrentIAM:
    def __init__(self, subject: AuthorizationSubject) -> None:
        self.subject = subject
        self.loads = 0
        self.enabled = True
        self.effect = "allow"
        self.conditions: dict[str, object] = {}
        self.scope_type = ScopeType.TENANT
        self.workspaces: frozenset[UUID] = frozenset()
        self.context_changes: dict[str, Any] = {}
        self.extra_grants: tuple[PolicyGrant, ...] = ()
        self.denials: list[str] = []

    async def load(self, **kwargs: Any) -> AuthorizationSnapshot | None:
        self.loads += 1
        if not self.enabled:
            return None
        subject = self.subject
        actions = tuple(
            f"{kind}:read" for kind in ("skill", "tool", "connector", "workflow_definition")
        )
        return AuthorizationSnapshot(
            replace(
                ActorContext(
                    subject.principal_id,
                    subject.actor_type,
                    subject.authentication_method,
                    subject.tenant_id,
                    UUID(int=99),
                    correlation_id=subject.correlation_id,
                    trace_id=subject.trace_id,
                ),
                **self.context_changes,
            ),
            (
                PolicyGrant(
                    UUID(int=98),
                    1,
                    self.effect,
                    actions,
                    self.conditions,
                    1,
                    policy_checksum(
                        effect=self.effect,
                        actions=actions,
                        conditions=self.conditions,
                        schema_version=1,
                    ),
                    self.scope_type,
                    workspace_scope=self.workspaces,
                ),
                *self.extra_grants,
            ),
        )

    async def record_denial(self, **kwargs: Any) -> None:
        self.denials.append(kwargs["category"])


class CountingStore:
    def __init__(self, versions: tuple[RegistryVersion, ...], owner: UUID) -> None:
        self.values = {value.reference: value for value in versions}
        self.records = {
            (ref.kind, ref.object_id): RegistryObjectRecord(
                ref.kind,
                ref.object_id,
                ref.scope.tenant_id,
                ref.scope.organization_id,
                ref.scope.workspace_id,
                owner,
                f"graph.{ref.object_id.hex}",
                "software graph",
                "active",
                1,
                ref.version,
            )
            for ref in self.values
        }
        self.calls: Counter[str] = Counter()
        self.version_reads: Counter[AssetVersionReference] = Counter()
        self.object_keys: list[tuple[tuple[AssetKind, UUID], ...]] = []
        self.during_versions: Callable[[], None] | None = None
        self.corrupt = False

    def load_version(self, reference: AssetVersionReference) -> RegistryVersion:
        self.version_reads[reference] += 1
        value = self.values[reference]
        body = value.snapshot_payload()
        if self.corrupt:
            body["version"] = reference.version + 1
        return version_from_snapshot(body, reference.checksum)

    async def get_objects(
        self, tenant_id: UUID, keys: tuple[tuple[AssetKind, UUID], ...]
    ) -> tuple[RegistryObjectRecord, ...]:
        self.calls["get_objects"] += 1
        self.object_keys.append(keys)
        return tuple(self.records[key] for key in keys if key in self.records)

    async def get_versions(
        self, tenant_id: UUID, references: tuple[AssetVersionReference, ...]
    ) -> tuple[RegistryVersion, ...]:
        self.calls["get_versions"] += 1
        values = tuple(self.load_version(ref) for ref in references if ref in self.values)
        if self.during_versions is not None:
            self.during_versions()
        return values

    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> RegistryObjectRecord | None:
        self.calls["get_object"] += 1
        return self.records.get((kind, object_id))

    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion | None:
        self.calls["get_version"] += 1
        return next(
            (
                self.load_version(ref)
                for ref in self.values
                if (ref.kind, ref.object_id, ref.version) == (kind, object_id, version)
            ),
            None,
        )


def subject() -> AuthorizationSubject:
    return AuthorizationSubject(
        UUID(int=4),
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        UUID(int=1),
        "software",
        "correlation",
        "trace",
    )


def version(scope: AssetScope, dependencies: tuple[RegistryVersion, ...] = ()) -> RegistryVersion:
    schema = {"type": "object"}
    binding = DeploymentBinding(
        AssetKind.SKILL,
        "graph.software.v1",
        "a" * 64,
        payload_checksum(schema),
        payload_checksum(schema),
    )
    definition = RegistryDefinition(
        "software graph",
        '{"type":"object"}',
        '{"type":"object"}',
        binding,
        canonical_object(RegistryGovernance(summary="software graph").model_dump(mode="json")),
        tuple(child.descriptor() for child in dependencies),
    )
    ref = AssetVersionReference(AssetKind.SKILL, scope, uuid4(), 1, "a" * 64)
    return RegistryVersion(
        replace(
            ref,
            checksum=payload_checksum(
                {
                    "kind": ref.kind.value,
                    "scope": ref.scope.to_payload(),
                    "object_id": str(ref.object_id),
                    "version": ref.version,
                    "definition": definition.to_payload(),
                }
            ),
        ),
        definition,
    )


def manifest(
    values: tuple[RegistryVersion, ...],
) -> dict[AssetVersionReference, ResolvedDependency]:
    return {
        value.reference: ResolvedDependency(value.descriptor(), value.definition.dependencies)
        for value in values
    }


def service(
    values: tuple[RegistryVersion, ...],
    actor: AuthorizationSubject | None = None,
) -> tuple[RegistryService, CountingStore, CurrentIAM, AuthorizationSubject]:
    actor = actor or subject()
    store, iam = CountingStore(values, actor.principal_id), CurrentIAM(actor)
    return (
        RegistryService(
            AuthorizationService(iam, iam),
            cast(RegistryStore, store),
            DeploymentCatalog(()),
        ),
        store,
        iam,
        actor,
    )


def diamond() -> tuple[RegistryVersion, ...]:
    scope = AssetScope(subject().tenant_id, UUID(int=2), UUID(int=3))
    leaf = version(scope)
    left, right = version(scope, (leaf,)), version(scope, (leaf,))
    return version(scope, (left, right)), left, right, leaf


async def legacy_graph(
    registry: RegistryService,
    actor: AuthorizationSubject,
    roots: tuple[AssetVersionReference, ...],
    expected: Mapping[AssetVersionReference, ResolvedDependency],
) -> dict[AssetVersionReference, tuple[RegistryObjectRecord, RegistryVersion]]:
    """Original checker read pattern, including Registry's repeated recursive traversal."""
    result: dict[AssetVersionReference, tuple[RegistryObjectRecord, RegistryVersion]] = {}

    async def visit(ref: AssetVersionReference) -> None:
        if ref in result:
            return
        record = await registry.get_object(actor, ref.kind, ref.object_id)
        value = await registry.get_version(actor, ref.kind, ref.object_id, ref.version)
        result[ref] = record, value
        for child in expected[ref].dependencies:
            await visit(child.reference)

    for ref in roots:
        await visit(ref)
    return result


async def test_selected_diamond_matches_original_with_unique_versions_and_live_iam() -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    expected = manifest(values)
    unrelated = version(values[0].reference.scope)
    # This node is not stored or authorized and must never become a selected read.
    expected[unrelated.reference] = ResolvedDependency(unrelated.descriptor())
    roots = (values[0].reference, values[1].reference, values[0].reference)
    original = await legacy_graph(registry, actor, roots, expected)
    original_calls, original_reads, original_iam = (
        store.calls.copy(),
        sum(store.version_reads.values()),
        iam.loads,
    )
    store.calls.clear()
    store.version_reads.clear()
    iam.loads = 0
    current = await registry.read_graph(actor, roots=roots, manifest=expected)
    assert current == original
    assert store.calls == {"get_objects": 2, "get_versions": 1}
    assert store.version_reads == {value.reference: 1 for value in values}
    assert iam.loads == 2  # Each boundary loads fresh IAM and checks every resource synchronously.
    assert all(
        (unrelated.reference.kind, unrelated.reference.object_id) not in keys
        for keys in store.object_keys
    )
    assert original_calls == {"get_object": 13, "get_version": 9}
    assert original_reads == 9 and original_iam == 13


async def test_explicit_legacy_store_fallback_still_reads_each_selected_version_once() -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    registry._store = cast(
        RegistryStore,
        SimpleNamespace(
            get_object=store.get_object,
            get_version=store.get_version,
        ),
    )
    result = await registry.read_graph(
        actor, roots=(values[0].reference,), manifest=manifest(values)
    )
    assert len(result) == 4
    assert store.calls == {"get_object": 8, "get_version": 4}
    assert store.version_reads == {value.reference: 1 for value in values}
    assert iam.loads == 2


@pytest.mark.parametrize("change", ["membership", "explicit_deny"])
async def test_initial_denial_audits_and_never_reads_version_bodies(change: str) -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    if change == "membership":
        iam.enabled = False
    else:
        iam.effect = "deny"
    with pytest.raises(AuthorizationDenied):
        await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    assert iam.loads == 1 and iam.denials
    assert store.calls == {"get_objects": 1} and not store.version_reads


@pytest.mark.parametrize("condition", ["owner", "status", "workspace", "explicit_deny"])
async def test_batch_boundary_evaluates_and_captures_each_resource_own_attributes(
    condition: str,
) -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    leaf = values[-1].reference
    key = leaf.kind, leaf.object_id
    if condition == "owner":
        iam.conditions = {"resource_owner": "actor"}
        store.records[key] = replace(store.records[key], owner_principal_id=uuid4())
    elif condition == "workspace":
        iam.scope_type = ScopeType.WORKSPACE
        iam.workspaces = frozenset({cast(UUID, leaf.scope.workspace_id)})
        store.records[key] = replace(store.records[key], workspace_id=uuid4())
    elif condition == "status":
        iam.conditions = {"resource_status": ["active"]}
        store.records[key] = replace(store.records[key], status="disabled")
    else:
        actions = ("skill:read",)
        conditions = {"resource_status": ["disabled"]}
        iam.extra_grants = (
            PolicyGrant(
                UUID(int=97),
                1,
                "deny",
                actions,
                conditions,
                1,
                policy_checksum(
                    effect="deny", actions=actions, conditions=conditions, schema_version=1
                ),
                ScopeType.TENANT,
            ),
        )
        store.records[key] = replace(store.records[key], status="disabled")
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    assert iam.loads == 1 and store.calls == {"get_objects": 1}
    assert len(capture.checks) == len(values)
    assert {check.resource_id for check in capture.checks} == {
        value.reference.object_id for value in values
    }
    denied = [check for check in capture.checks if not check.allowed]
    assert len(denied) == 1 and denied[0].resource_id == leaf.object_id
    assert all(check.origin == "iam" for check in capture.checks)
    assert iam.denials == [f"authorization:{denied[0].reason_code}"]


@pytest.mark.parametrize(
    "field", ["tenant_id", "principal_id", "actor_type", "authentication_method"]
)
async def test_graph_batch_rejects_inexact_actor_before_version_io(field: str) -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    changes = {
        "tenant_id": uuid4(),
        "principal_id": uuid4(),
        "actor_type": ActorType.HUMAN,
        "authentication_method": AuthenticationMethod.BROWSER_SESSION,
    }
    iam.context_changes = {field: changes[field]}
    with pytest.raises(AuthorizationDenied):
        await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    assert iam.loads == 1 and store.calls == {"get_objects": 1}
    assert iam.denials == ["authorization:actor_context_mismatch"]


async def test_second_graph_invocation_does_not_reuse_prior_allowed_snapshot() -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    assert iam.loads == 2
    iam.enabled = False
    with pytest.raises(AuthorizationDenied):
        await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    assert iam.loads == 3
    assert store.calls == {"get_objects": 3, "get_versions": 1}


class PerResourceAuthorization(AuthorizationService):
    """Previous per-resource snapshot loads at the exact same graph boundaries."""

    async def authorize_many(
        self,
        *,
        targets: tuple[tuple[AuthorizationRequest, ResourceAttributes], ...],
        **kwargs: Any,
    ) -> tuple[ActorContext | None, tuple[AuthorizationDecision, ...]]:
        context = None
        decisions = []
        for target, attrs in targets:
            context, decision = await self.authorize(request=target, resource=attrs, **kwargs)
            decisions.append(decision)
        return context, tuple(decisions)


async def test_batch_keeps_every_original_iam_capture_position_with_two_fresh_loads() -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    registry._authorization = PerResourceAuthorization(iam, iam)
    with capture_authorizations() as original_capture:
        original = await registry.read_graph(
            actor, roots=(values[0].reference,), manifest=manifest(values)
        )
    assert iam.loads == 8
    iam.loads = 0
    store.calls.clear()
    registry._authorization = AuthorizationService(iam, iam)
    with capture_authorizations() as batch_capture:
        current = await registry.read_graph(
            actor, roots=(values[0].reference,), manifest=manifest(values)
        )
    assert current == original
    assert batch_capture.checks == original_capture.checks
    assert batch_capture.snapshots == original_capture.snapshots
    assert len(batch_capture.checks) == 8 and iam.loads == 2
    assert store.calls == {"get_objects": 2, "get_versions": 1}


@pytest.mark.parametrize(
    "change",
    [
        "membership",
        "explicit_deny",
        "status",
        "owner",
        "scope",
        "disappear",
    ],
)
async def test_live_permission_and_metadata_fence_rejects_changes_during_version_io(
    change: str,
) -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    key = values[-1].reference.kind, values[-1].reference.object_id

    def mutate() -> None:
        if change == "membership":
            iam.enabled = False
        elif change == "explicit_deny":
            iam.effect = "deny"
        elif change == "disappear":
            del store.records[key]
        else:
            fields: dict[str, dict[str, Any]] = {
                "status": {"status": "disabled"},
                "owner": {"owner_principal_id": uuid4()},
                "scope": {"workspace_id": uuid4()},
            }
            store.records[key] = replace(store.records[key], **fields[change])

    store.during_versions = mutate
    error = (
        AuthorizationDenied
        if change in {"membership", "explicit_deny"}
        else (ResourceNotFound if change == "disappear" else RegistrySnapshotInvalid)
    )
    with pytest.raises(error):
        await registry.read_graph(actor, roots=(values[0].reference,), manifest=manifest(values))
    if change in {"membership", "explicit_deny"}:
        assert iam.denials and iam.loads == 2


@pytest.mark.parametrize("change", ["name", "revision", "latest_version"])
async def test_authoring_metadata_advances_without_rebinding_the_pinned_version(
    change: str,
) -> None:
    values = diamond()
    registry, store, iam, actor = service(values)
    old = values[-1]
    key = old.reference.kind, old.reference.object_id

    def advance_authoring() -> None:
        record = store.records[key]
        if change == "name":
            store.records[key] = replace(record, name="renamed current capability")
        elif change == "revision":
            store.records[key] = replace(record, revision=record.revision + 1)
        else:
            definition = replace(old.definition, name="new immutable capability version")
            payload = {
                **old.snapshot_payload(),
                "version": 2,
                "definition": definition.to_payload(),
            }
            current = RegistryVersion(
                replace(old.reference, version=2, checksum=payload_checksum(payload)),
                definition,
            )
            store.values[current.reference] = current
            store.records[key] = replace(
                record,
                name="renamed current capability",
                revision=record.revision + 1,
                current_version=current.reference.version,
            )

    store.during_versions = advance_authoring
    graph = await registry.read_graph(
        actor, roots=(values[0].reference,), manifest=manifest(values)
    )
    current_metadata, pinned = graph[old.reference]
    assert current_metadata == store.records[key]
    assert pinned.reference == old.reference
    assert pinned.snapshot_payload() == old.snapshot_payload()
    assert pinned.definition.name == old.definition.name
    assert store.version_reads == {value.reference: 1 for value in values}
    assert iam.loads == 2
    if change == "latest_version":
        assert current_metadata.current_version == 2
        assert pinned.reference.version == 1


@pytest.mark.parametrize(
    "damage", ["body", "pin", "missing", "cross_tenant", "edges", "descriptor", "parent_scope"]
)
async def test_persisted_integrity_and_pins_are_checked(damage: str) -> None:
    values = diamond()
    registry, store, _iam, actor = service(values)
    expected = manifest(values)
    root = values[0].reference
    if damage == "body":
        store.corrupt = True
    elif damage == "pin":
        wrong = replace(root, checksum="b" * 64)
        expected[wrong] = replace(
            expected[root], descriptor=replace(expected[root].descriptor, reference=wrong)
        )
        root = wrong
    elif damage == "missing":
        del store.values[values[-1].reference]
    elif damage == "cross_tenant":
        key = root.kind, root.object_id
        store.records[key] = replace(store.records[key], tenant_id=uuid4())
    elif damage == "parent_scope":
        key = root.kind, root.object_id
        store.records[key] = replace(store.records[key], workspace_id=uuid4())
    elif damage == "edges":
        expected[root] = replace(expected[root], dependencies=())
    else:
        expected[root] = replace(
            expected[root],
            descriptor=replace(expected[root].descriptor, implementation_digest="c" * 64),
        )
    with pytest.raises(RegistrySnapshotInvalid):
        await registry.read_graph(actor, roots=(root,), manifest=expected)


@pytest.mark.parametrize("damage", ["cycle", "scope", "foreign_tenant", "conflict", "missing_node"])
async def test_invalid_selected_manifest_rejects_before_database_reads(damage: str) -> None:
    values = diamond()
    registry, store, _iam, actor = service(values)
    expected = manifest(values)
    root, leaf = values[0].reference, values[-1].reference
    if damage == "cycle":
        expected[leaf] = replace(expected[leaf], dependencies=(expected[root].descriptor,))
    elif damage in {"scope", "foreign_tenant"}:
        scope = replace(
            leaf.scope,
            **({"tenant_id": uuid4()} if damage == "foreign_tenant" else {"workspace_id": uuid4()}),
        )
        wrong = replace(leaf, scope=scope)
        descriptor = replace(expected[leaf].descriptor, reference=wrong)
        expected[wrong] = ResolvedDependency(descriptor)
        expected[root] = replace(expected[root], dependencies=(descriptor,))
    elif damage == "missing_node":
        del expected[leaf]
    else:
        wrong = replace(leaf, checksum="d" * 64)
        descriptor = replace(expected[leaf].descriptor, reference=wrong)
        expected[wrong] = ResolvedDependency(descriptor)
        expected[root] = replace(
            expected[root], dependencies=(*expected[root].dependencies, descriptor)
        )
    with pytest.raises(RegistrySnapshotInvalid):
        await registry.read_graph(actor, roots=(root,), manifest=expected)
    assert not store.calls


@pytest.mark.parametrize("count", [128, 129])
async def test_unique_node_bound(count: int) -> None:
    values = tuple(version(AssetScope(subject().tenant_id)) for _ in range(count))
    registry, store, _iam, actor = service(values)
    if count == 129:
        with pytest.raises(RegistrySnapshotInvalid):
            await registry.read_graph(
                actor, roots=tuple(value.reference for value in values), manifest=manifest(values)
            )
        assert not store.calls
    else:
        result = await registry.read_graph(
            actor, roots=tuple(value.reference for value in values), manifest=manifest(values)
        )
        assert len(result) == count


@pytest.mark.parametrize("count", [25, 26])
async def test_depth_bound_including_a_previously_loaded_shared_subtree(count: int) -> None:
    values = [version(AssetScope(subject().tenant_id))]
    for _ in range(count - 1):
        values.append(version(values[0].reference.scope, (values[-1],)))
    registry, store, _iam, actor = service(tuple(values))
    roots = values[1].reference, values[-1].reference
    if count == 26:
        with pytest.raises(RegistrySnapshotInvalid):
            await registry.read_graph(actor, roots=roots, manifest=manifest(tuple(values)))
        assert not store.calls
    else:
        assert (
            len(await registry.read_graph(actor, roots=roots, manifest=manifest(tuple(values))))
            == count
        )


async def test_disabled_historical_registry_versions_remain_readable() -> None:
    values = diamond()
    registry, store, _iam, actor = service(values)
    for key, record in store.records.items():
        store.records[key] = replace(record, status="disabled")
    assert (
        await registry.get_version(
            actor, values[0].reference.kind, values[0].reference.object_id, 1
        )
    ).descriptor() == values[0].descriptor()
    result = await registry.read_graph(
        actor, roots=(values[0].reference,), manifest=manifest(values)
    )
    assert all(record.status == "disabled" for record, _ in result.values())


async def test_agent_checked_semantics_match_original_registry_reads() -> None:
    fixture = DecisionFixture()
    registry, store, iam, _actor = service(tuple(fixture.records.values()), fixture.subject)
    fixture.checker._registry = registry
    current = await fixture.check()
    current_calls, current_iam = store.calls.copy(), iam.loads
    store.calls.clear()
    store.version_reads.clear()
    iam.loads = 0

    async def original_read(
        subject: AuthorizationSubject,
        *,
        roots: tuple[AssetVersionReference, ...],
        manifest: Mapping[AssetVersionReference, ResolvedDependency],
    ) -> Mapping[AssetVersionReference, tuple[RegistryObjectRecord, RegistryVersion]]:
        return await legacy_graph(registry, subject, roots, manifest)

    registry.read_graph = original_read  # type: ignore[method-assign]
    original = await fixture.check()
    assert current == original
    assert current_calls == {"get_objects": 2, "get_versions": 1}
    assert current_iam == 2
    assert store.calls == {"get_object": 5, "get_version": 3}
    assert iam.loads == 5
