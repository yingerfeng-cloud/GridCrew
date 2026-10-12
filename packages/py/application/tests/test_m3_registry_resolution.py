from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application.registry_resolution import (
    DependencyResolutionError,
    DependencyResolver,
    DeploymentCatalog,
    ResolvedDependency,
)
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
)
from gridcrew_domain.registry import DeploymentBinding


def descriptor(scope: AssetScope, *, kind: AssetKind = AssetKind.SKILL) -> DependencyDescriptor:
    return DependencyDescriptor(
        AssetVersionReference(kind, scope, uuid4(), 1, "a" * 64),
        binding_id="test.bound.v1",
        implementation_digest="b" * 64,
        input_schema_checksum="c" * 64,
        output_schema_checksum="d" * 64,
    )


class AuthorizedSoftwareStore:
    """Software fixture only; these values are never treated as deployed/HTTP proof."""

    def __init__(self, nodes: tuple[ResolvedDependency, ...]) -> None:
        self.nodes = {node.descriptor.reference.identity: node for node in nodes}
        self.reads: list[AssetVersionReference] = []

    async def load_authorized(self, reference: AssetVersionReference) -> ResolvedDependency | None:
        self.reads.append(reference)
        return self.nodes.get(reference.identity)


def catalog() -> DeploymentCatalog:
    return DeploymentCatalog(
        (DeploymentBinding(AssetKind.SKILL, "test.bound.v1", "b" * 64, "c" * 64, "d" * 64),)
    )


async def test_shared_dependency_resolves_once_and_closure_digest_is_order_independent() -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    left, right, leaf = (descriptor(scope) for _ in range(3))
    store = AuthorizedSoftwareStore(
        (
            ResolvedDependency(left, (leaf,)),
            ResolvedDependency(right, (leaf,)),
            ResolvedDependency(leaf),
        )
    )
    resolver = DependencyResolver(store, catalog())
    closure = await resolver.resolve(scope=scope, roots=(left, right))
    assert len(closure.nodes) == 3 and len(store.reads) == 3
    assert closure.checksum == (await resolver.resolve(scope=scope, roots=(right, left))).checksum


@pytest.mark.parametrize(
    "case", ["missing", "disabled", "cycle", "digest", "binding", "schema", "pin"]
)
async def test_invalid_closure_is_rejected(case: str) -> None:
    scope = AssetScope(uuid4())
    root, child = descriptor(scope), descriptor(scope)
    nodes = [ResolvedDependency(root, (child,)), ResolvedDependency(child)]
    if case == "missing":
        nodes.pop()
    elif case == "disabled":
        nodes[1] = replace(nodes[1], available=False)
    elif case == "cycle":
        nodes[1] = replace(nodes[1], dependencies=(root,))
    elif case == "digest":
        nodes[1] = replace(
            nodes[1],
            descriptor=replace(child, reference=replace(child.reference, checksum="e" * 64)),
        )
    elif case == "binding":
        nodes[1] = replace(nodes[1], descriptor=replace(child, binding_id="not.deployed"))
        nodes[0] = replace(nodes[0], dependencies=(nodes[1].descriptor,))
    elif case == "schema":
        nodes[1] = replace(nodes[1], descriptor=replace(child, input_schema_checksum="e" * 64))
        nodes[0] = replace(nodes[0], dependencies=(nodes[1].descriptor,))
    else:
        other = replace(child, reference=replace(child.reference, version=2))
        nodes[0] = replace(nodes[0], dependencies=(child, other))
    with pytest.raises(DependencyResolutionError):
        await DependencyResolver(AuthorizedSoftwareStore(tuple(nodes)), catalog()).resolve(
            scope=scope, roots=(root,)
        )


@pytest.mark.parametrize("foreign", ["tenant", "organization", "workspace", "narrower"])
async def test_cross_scope_reference_is_denied_before_read(foreign: str) -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    target = scope
    if foreign == "tenant":
        target = replace(scope, tenant_id=uuid4())
    elif foreign == "organization":
        target = replace(scope, organization_id=uuid4())
    elif foreign == "workspace":
        target = replace(scope, workspace_id=uuid4())
    else:
        scope = AssetScope(scope.tenant_id)
    root = descriptor(target)
    store = AuthorizedSoftwareStore((ResolvedDependency(root),))
    with pytest.raises(DependencyResolutionError, match="outside"):
        await DependencyResolver(store, catalog()).resolve(scope=scope, roots=(root,))
    assert store.reads == []


async def test_broader_dependency_does_not_grant_access_without_authorized_store() -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    root = descriptor(AssetScope(scope.tenant_id))
    store = AuthorizedSoftwareStore(())
    with pytest.raises(DependencyResolutionError, match="unauthorized"):
        await DependencyResolver(store, catalog()).resolve(scope=scope, roots=(root,))


def test_resolved_dependency_detaches_caller_owned_edges() -> None:
    scope = AssetScope(uuid4())
    root, child = descriptor(scope), descriptor(scope)
    caller_edges = [child]
    node = ResolvedDependency(root, caller_edges)  # type: ignore[arg-type]
    caller_edges.clear()
    assert node.dependencies == (child,)
    with pytest.raises(ValueError, match="server boolean"):
        ResolvedDependency(root, available="true")  # type: ignore[arg-type]


async def test_required_binding_dependencies_are_rechecked_when_resolving_stored_closure() -> None:
    scope = AssetScope(uuid4())
    root = descriptor(scope)
    child = descriptor(scope, kind=AssetKind.TOOL)
    bound = DeploymentCatalog(
        (
            DeploymentBinding(AssetKind.SKILL, "test.bound.v1", "b" * 64, "c" * 64, "d" * 64),
            DeploymentBinding(AssetKind.TOOL, "test.bound.v1", "b" * 64, "c" * 64, "d" * 64),
        ),
        required_dependencies={
            (AssetKind.SKILL, "test.bound.v1"): ((AssetKind.TOOL, "test.bound.v1"),)
        },
    )
    with pytest.raises(DependencyResolutionError, match="requires"):
        await DependencyResolver(
            AuthorizedSoftwareStore((ResolvedDependency(root),)), bound
        ).resolve(scope=scope, roots=(root,))
    closure = await DependencyResolver(
        AuthorizedSoftwareStore((ResolvedDependency(root, (child,)), ResolvedDependency(child))),
        bound,
    ).resolve(scope=scope, roots=(root,))
    assert len(closure.nodes) == 2
