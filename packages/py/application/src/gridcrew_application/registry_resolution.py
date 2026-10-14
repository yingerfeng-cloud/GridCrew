"""Resolve authorized immutable dependency closures against a trusted deployment catalog."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from gridcrew_domain.assembly import (
    REGISTRY_KINDS,
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import DeploymentBinding


class DependencyResolutionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ResolvedDependency:
    descriptor: DependencyDescriptor
    dependencies: tuple[DependencyDescriptor, ...] = ()
    available: bool = True

    def __post_init__(self) -> None:
        if type(self.available) is not bool:
            raise ValueError("dependency availability must be a server boolean fact")
        object.__setattr__(self, "dependencies", tuple(self.dependencies))


class DependencyStore(Protocol):
    async def load_authorized(self, reference: AssetVersionReference) -> ResolvedDependency | None:
        """Authenticate/authorize each node; rehash its stored body before returning it."""
        ...


class DeploymentCatalog:
    def __init__(
        self,
        bindings: tuple[DeploymentBinding, ...],
        *,
        required_dependencies: dict[tuple[AssetKind, str], tuple[tuple[AssetKind, str], ...]]
        | None = None,
    ) -> None:
        entries = {(entry.kind, entry.binding_id): entry for entry in bindings}
        if len(entries) != len(bindings):
            raise ValueError("duplicate deployment bindings")
        self._entries = MappingProxyType(entries)
        requirements = required_dependencies or {}
        if any(
            key not in entries or any(child not in entries for child in children)
            for key, children in requirements.items()
        ):
            raise ValueError("deployment requirements must name real bindings")
        self._requirements = MappingProxyType(
            {key: tuple(value) for key, value in requirements.items()}
        )

    def verify_registration(
        self, binding: DeploymentBinding, dependencies: tuple[DependencyDescriptor, ...]
    ) -> None:
        actual = {(dep.reference.kind, dep.binding_id) for dep in dependencies}
        if not set(self._requirements.get((binding.kind, binding.binding_id), ())) <= actual:
            raise DependencyResolutionError("handler requires its declared deployed dependencies")

    def lookup(self, kind: AssetKind, binding_id: str) -> DeploymentBinding:
        binding = self._entries.get((kind, binding_id))
        if binding is None:
            raise DependencyResolutionError("binding is not deployed")
        return binding

    def bindings(self, kind: AssetKind) -> tuple[DeploymentBinding, ...]:
        """Packaged server bindings only; this does not prove a running worker is available."""
        return tuple(
            sorted(
                (entry for entry in self._entries.values() if entry.kind is kind),
                key=lambda entry: entry.binding_id,
            )
        )

    def verify(self, descriptor: DependencyDescriptor) -> None:
        reference = descriptor.reference
        if reference.kind not in REGISTRY_KINDS:
            return
        binding = self._entries.get((reference.kind, descriptor.binding_id or ""))
        if binding is None:
            raise DependencyResolutionError("binding is not deployed")
        actual = (
            descriptor.implementation_digest,
            descriptor.input_schema_checksum,
            descriptor.output_schema_checksum,
        )
        expected = (
            binding.implementation_digest,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        )
        if actual != expected:
            raise DependencyResolutionError("binding implementation or schema has drifted")


def scope_allows(target: AssetScope, dependency: AssetScope) -> bool:
    return (
        target.tenant_id == dependency.tenant_id
        and (
            dependency.organization_id is None
            or dependency.organization_id == target.organization_id
        )
        and (dependency.workspace_id is None or dependency.workspace_id == target.workspace_id)
    )


@dataclass(frozen=True, slots=True)
class DependencyClosure:
    scope: AssetScope
    nodes: tuple[ResolvedDependency, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "nodes", tuple(self.nodes))

    @property
    def checksum(self) -> str:
        return payload_checksum(
            {
                "scope": self.scope.to_payload(),
                "nodes": [
                    {
                        "descriptor": node.descriptor.to_payload(),
                        "dependencies": [
                            d.to_payload()
                            for d in sorted(node.dependencies, key=lambda d: d.reference.identity)
                        ],
                    }
                    for node in self.nodes
                ],
            }
        )


class DependencyResolver:
    def __init__(self, store: DependencyStore, catalog: DeploymentCatalog) -> None:
        self._store = store
        self._catalog = catalog

    async def resolve(
        self, *, scope: AssetScope, roots: tuple[DependencyDescriptor, ...]
    ) -> DependencyClosure:
        nodes: dict[tuple[AssetKind, object, object, int], ResolvedDependency] = {}
        visiting: set[tuple[AssetKind, object, object, int]] = set()
        pins: dict[tuple[AssetKind, object, object], AssetVersionReference] = {}

        async def visit(expected: DependencyDescriptor, depth: int) -> None:
            reference = expected.reference
            identity = reference.identity
            if depth > 24:
                raise DependencyResolutionError("dependency closure exceeds depth limit")
            if not scope_allows(scope, reference.scope):
                raise DependencyResolutionError("dependency is outside assembly scope")
            previous = pins.get(identity[:3])
            if previous is not None and previous != reference:
                raise DependencyResolutionError("conflicting version pins")
            pins[identity[:3]] = reference
            if identity in visiting:
                raise DependencyResolutionError("dependency cycle")
            if identity in nodes:
                if nodes[identity].descriptor != expected:
                    raise DependencyResolutionError("conflicting dependency descriptors")
                return
            if len(nodes) + len(visiting) >= 128:
                raise DependencyResolutionError("dependency closure exceeds node limit")
            node = await self._store.load_authorized(reference)
            if node is None or not node.available:
                raise DependencyResolutionError("dependency unavailable or unauthorized")
            if node.descriptor != expected:
                raise DependencyResolutionError("resolved version or checksum does not match pin")
            self._catalog.verify(node.descriptor)
            if reference.kind in REGISTRY_KINDS:
                self._catalog.verify_registration(
                    self._catalog.lookup(reference.kind, node.descriptor.binding_id or ""),
                    node.dependencies,
                )
            visiting.add(identity)
            for child in sorted(node.dependencies, key=lambda d: d.reference.identity):
                await visit(child, depth + 1)
            visiting.remove(identity)
            nodes[identity] = node

        for root in sorted(roots, key=lambda d: d.reference.identity):
            await visit(root, 0)
        return DependencyClosure(scope, tuple(nodes[k] for k in sorted(nodes)))
