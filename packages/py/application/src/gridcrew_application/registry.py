"""Authorized capability authoring; no model/tool invocation or publication qualification."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.registry import (
    CreateRegistryObjectRequest,
    CreateRegistryVersionRequest,
    RegistrySnapshot,
    UpdateRegistryObjectRequest,
)
from gridcrew_domain.assembly import (
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import (
    DeploymentBinding,
    RegistryDefinition,
    RegistryVersion,
    canonical_object,
)

from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    PlatformApplicationError,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    ACTION_CATALOG,
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    ResourceAttributes,
    evaluate,
    policy_checksum,
)
from gridcrew_application.registry_resolution import (
    DependencyResolutionError,
    DependencyResolver,
    DeploymentCatalog,
    ResolvedDependency,
    scope_allows,
)

RegistryObjectRecord = VersionedObjectRecord

NAMES = {
    AssetKind.SKILL: "skill",
    AssetKind.WORKFLOW: "workflow_definition",
    AssetKind.TOOL: "tool",
    AssetKind.CONNECTOR: "connector",
}


class RegistryNotReady(PlatformApplicationError):
    code = "GC-REGISTRY-NOT-READY"
    status_code = 503


class RegistrySnapshotInvalid(PlatformApplicationError):
    code = "GC-REGISTRY-SNAPSHOT-INVALID"
    status_code = 500


class RegistryStore(Protocol):
    async def list_objects(
        self, tenant_id: UUID, kind: AssetKind
    ) -> tuple[RegistryObjectRecord, ...]: ...
    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> RegistryObjectRecord | None: ...
    async def get_objects(
        self, tenant_id: UUID, keys: tuple[tuple[AssetKind, UUID], ...]
    ) -> tuple[RegistryObjectRecord, ...]: ...
    async def scope_is_active(self, scope: AssetScope) -> bool: ...
    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool: ...
    async def create_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        payload: CreateRegistryObjectRequest,
        metadata: MutationMetadata,
    ) -> RegistryObjectRecord: ...
    async def update_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        object_id: UUID,
        expected_revision: int,
        payload: UpdateRegistryObjectRequest,
        metadata: MutationMetadata,
    ) -> RegistryObjectRecord: ...
    async def list_versions(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> tuple[RegistryVersion, ...]: ...
    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion | None: ...
    async def get_versions(
        self, tenant_id: UUID, references: tuple[AssetVersionReference, ...]
    ) -> tuple[RegistryVersion, ...]: ...
    async def create_version(
        self,
        *,
        context: ActorContext,
        value: RegistryVersion,
        expected_revision: int,
        expected_current_version: int,
        metadata: MutationMetadata,
    ) -> RegistryVersion: ...


def version_from_snapshot(snapshot: Mapping[str, object], checksum: str) -> RegistryVersion:
    try:
        stored = RegistrySnapshot.model_validate(snapshot)
        definition = stored.definition
        kind = AssetKind(stored.kind)
        binding = DeploymentBinding(
            kind,
            definition.binding_id,
            definition.implementation_digest,
            definition.input_schema_checksum,
            definition.output_schema_checksum,
            definition.workflow_type,
            definition.workflow_build_id,
            definition.workflow_contract_version,
        )
        domain = RegistryDefinition(
            definition.name,
            canonical_object(dict(definition.input_schema)),
            canonical_object(dict(definition.output_schema)),
            binding,
            canonical_object(definition.details.model_dump(mode="json")),
            tuple(
                DependencyDescriptor(
                    asset_reference_from_contract(dep.reference),
                    dep.binding_id,
                    dep.implementation_digest,
                    dep.input_schema_checksum,
                    dep.output_schema_checksum,
                )
                for dep in definition.dependencies
            ),
            definition.schema_version,
        )
        reference = AssetVersionReference(
            kind,
            AssetScope(
                stored.scope.tenant_id, stored.scope.organization_id, stored.scope.workspace_id
            ),
            stored.object_id,
            stored.version,
            checksum,
        )
        return RegistryVersion(reference, domain)
    except (TypeError, ValueError) as error:
        raise RegistrySnapshotInvalid(
            "Persisted capability version failed integrity checks"
        ) from error


class RegistryService:
    async def resolve_dependencies(
        self,
        subject: AuthorizationSubject,
        scope: AssetScope,
        roots: tuple[DependencyDescriptor, ...],
    ) -> None:
        try:
            await DependencyResolver(_AuthorizedDependencies(self, subject), self._catalog).resolve(
                scope=scope, roots=roots
            )
        except DependencyResolutionError:
            raise InvalidMutation("Capability closure is unavailable or invalid") from None

    def __init__(
        self, authorization: AuthorizationService, store: RegistryStore, catalog: DeploymentCatalog
    ) -> None:
        self._authorization, self._store, self._catalog = authorization, store, catalog

    async def _require(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        operation: str,
        object_id: UUID,
        scope: AssetScope,
        owner: UUID,
        status: str,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        action = Action(f"{NAMES[kind]}:{operation}")
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value,
                NAMES[kind],
                object_id,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            resource=ResourceAttributes(owner_principal_id=owner, status=status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("The requested capability action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def _object(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> RegistryObjectRecord:
        record = await self._store.get_object(subject.tenant_id, kind, object_id)
        if record is None:
            raise ResourceNotFound("Capability not found")
        return record

    async def authoring_bindings(
        self, subject: AuthorizationSubject, kind: AssetKind, scope: AssetScope
    ) -> tuple[DeploymentBinding, ...]:
        if scope.tenant_id != subject.tenant_id or not await self._store.scope_is_active(scope):
            raise ResourceNotFound("Active target scope not found")
        await self._require(
            subject,
            kind,
            "manage",
            scope.workspace_id or scope.organization_id or scope.tenant_id,
            scope,
            subject.principal_id,
            "active",
        )
        return self._catalog.bindings(kind)

    async def get_object(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> RegistryObjectRecord:
        record = await self._object(subject, kind, object_id)
        await self._require(
            subject, kind, "read", record.id, record.scope, record.owner_principal_id, record.status
        )
        return record

    async def list_objects(
        self, subject: AuthorizationSubject, kind: AssetKind, *, limit: int, cursor: str | None
    ) -> Page[RegistryObjectRecord]:
        snapshot = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        action = Action(f"{NAMES[kind]}:read")
        if snapshot is None or not _valid_list_grants(snapshot, action):
            raise AuthorizationDenied("Capability collection access is not allowed")
        records = await self._store.list_objects(subject.tenant_id, kind)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action.value,
                    NAMES[kind],
                    record.id,
                    ResourceScope(record.tenant_id, record.organization_id, record.workspace_id),
                ),
                ResourceAttributes(record.owner_principal_id, record.status),
            ).allowed
        )
        return _page(visible, subject=subject, kind=kind, limit=limit, cursor=cursor)

    async def create_object(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        payload: CreateRegistryObjectRequest,
        *,
        idempotency_key: str,
    ) -> RegistryObjectRecord:
        scope = AssetScope(subject.tenant_id, payload.organization_id, payload.workspace_id)
        if not await self._store.scope_is_active(scope):
            raise ResourceNotFound("Active target scope not found")
        context, decision = await self._require(
            subject,
            kind,
            "manage",
            scope.workspace_id or scope.organization_id or scope.tenant_id,
            scope,
            payload.owner_principal_id,
            "active",
        )
        if not await self._store.owner_is_active_human(
            subject.tenant_id, payload.owner_principal_id
        ):
            raise InvalidMutation("An active human owner in this tenant is required")
        _trimmed(payload.name, payload.reason)
        return await self._store.create_object(
            context=context,
            kind=kind,
            payload=payload,
            metadata=mutation_metadata(
                context,
                decision,
                Action(f"{NAMES[kind]}:manage"),
                idempotency_key,
                {"operation": "create", "kind": kind.value, **payload.model_dump(mode="json")},
                reason=payload.reason,
            ),
        )

    async def update_object(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        object_id: UUID,
        payload: UpdateRegistryObjectRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
        operation: str = "update",
    ) -> RegistryObjectRecord:
        record = await self._object(subject, kind, object_id)
        context, decision = await self._require(
            subject,
            kind,
            "manage",
            record.id,
            record.scope,
            record.owner_principal_id,
            record.status,
        )
        if type(expected_revision) is not int or expected_revision < 1:
            raise InvalidMutation("A positive If-Match revision is required")
        _trimmed(payload.reason, *([payload.name] if payload.name is not None else []))
        if payload.owner_principal_id is not None:
            await self._require(
                subject,
                kind,
                "manage",
                record.id,
                record.scope,
                payload.owner_principal_id,
                payload.status or record.status,
            )
            if not await self._store.owner_is_active_human(
                subject.tenant_id, payload.owner_principal_id
            ):
                raise InvalidMutation("An active human owner in this tenant is required")
        return await self._store.update_object(
            context=context,
            kind=kind,
            object_id=record.id,
            expected_revision=expected_revision,
            payload=payload,
            metadata=mutation_metadata(
                context,
                decision,
                Action(f"{NAMES[kind]}:manage"),
                idempotency_key,
                {
                    "operation": operation,
                    "kind": kind.value,
                    "object_id": str(record.id),
                    "expected_revision": expected_revision,
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )

    async def get_version(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID, version: int
    ) -> RegistryVersion:
        _, value = await self.get_object_version(subject, kind, object_id, version)
        return value

    async def get_object_version(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID, version: int
    ) -> tuple[RegistryObjectRecord, RegistryVersion]:
        record = await self.get_object(subject, kind, object_id)
        value = await self._store.get_version(subject.tenant_id, kind, record.id, version)
        if value is None:
            raise ResourceNotFound("Capability version not found")
        await self._read_dependencies(subject, value, set(), 0)
        return record, value

    async def read_graph(
        self,
        subject: AuthorizationSubject,
        *,
        roots: tuple[AssetVersionReference, ...],
        manifest: Mapping[AssetVersionReference, ResolvedDependency],
    ) -> Mapping[AssetVersionReference, tuple[RegistryObjectRecord, RegistryVersion]]:
        """Read only selected pinned closure, with live authorization around version I/O.

        The manifest is an expectation, never a substitute for persisted bodies or
        current resource attributes. Nothing loaded here survives this call.
        """
        selected: dict[AssetVersionReference, ResolvedDependency] = {}
        heights: dict[AssetVersionReference, int] = {}
        visiting: set[tuple[AssetKind, UUID, UUID, int]] = set()
        pins: dict[tuple[AssetKind, UUID, UUID], AssetVersionReference] = {}

        def visit(reference: AssetVersionReference, depth: int) -> None:
            identity = reference.identity
            previous = pins.get(identity[:3])
            if (
                reference.kind not in NAMES
                or reference.scope.tenant_id != subject.tenant_id
                or depth > 24
                or identity in visiting
                or (previous is not None and previous != reference)
            ):
                raise RegistrySnapshotInvalid("Selected capability dependency graph is invalid")
            pins[identity[:3]] = reference
            expected = manifest.get(reference)
            if expected is None or expected.descriptor.reference != reference:
                raise RegistrySnapshotInvalid("Selected capability dependency pin is invalid")
            if reference in selected:
                if depth + heights[reference] > 24:
                    raise RegistrySnapshotInvalid("Selected capability dependency graph is invalid")
                return
            if len(selected) + len(visiting) >= 128:
                raise RegistrySnapshotInvalid("Selected capability dependency graph is invalid")
            visiting.add(identity)
            for dependency in expected.dependencies:
                if not scope_allows(reference.scope, dependency.reference.scope):
                    raise RegistrySnapshotInvalid("Selected capability dependency scope is invalid")
                child = manifest.get(dependency.reference)
                if child is None or child.descriptor != dependency:
                    raise RegistrySnapshotInvalid("Selected capability dependency pin is invalid")
                visit(dependency.reference, depth + 1)
            visiting.remove(identity)
            selected[reference] = expected
            heights[reference] = max(
                (heights[dependency.reference] + 1 for dependency in expected.dependencies),
                default=0,
            )

        for reference in roots:
            visit(reference, 0)
        references = tuple(sorted(selected, key=lambda ref: ref.identity))
        if not references:
            return MappingProxyType({})
        keys = tuple((ref.kind, ref.object_id) for ref in references)

        async def current_objects() -> dict[tuple[AssetKind, UUID], RegistryObjectRecord]:
            batch = getattr(self._store, "get_objects", None)
            if batch is not None:
                rows = await batch(subject.tenant_id, keys)
            else:
                # Compatibility for explicit legacy stores; production implements the batch port.
                rows = tuple(
                    [
                        record
                        for kind, object_id in keys
                        if (
                            record := await self._store.get_object(
                                subject.tenant_id, kind, object_id
                            )
                        )
                        is not None
                    ]
                )
            records = {(record.kind, record.id): record for record in rows}
            if len(records) != len(rows) or any(
                key not in keys or record.tenant_id != subject.tenant_id
                for key, record in records.items()
            ):
                raise RegistrySnapshotInvalid("Persisted capability identity is invalid")
            for key in keys:
                record = records.get(key)
                if record is None:
                    raise ResourceNotFound("Capability not found")
            context, decisions = await self._authorization.authorize_many(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                targets=tuple(
                    (
                        AuthorizationRequest(
                            Action(f"{NAMES[records[key].kind]}:read").value,
                            NAMES[records[key].kind],
                            records[key].id,
                            ResourceScope(
                                records[key].tenant_id,
                                records[key].organization_id,
                                records[key].workspace_id,
                            ),
                        ),
                        ResourceAttributes(
                            owner_principal_id=records[key].owner_principal_id,
                            status=records[key].status,
                        ),
                    )
                    for key in keys
                ),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if context is None or any(not decision.allowed for decision in decisions):
                raise AuthorizationDenied("The requested capability action is not allowed")
            return records

        before = await current_objects()
        batch_versions = getattr(self._store, "get_versions", None)
        if batch_versions is not None:
            versions = await batch_versions(subject.tenant_id, references)
        else:
            versions = tuple(
                [
                    value
                    for ref in references
                    if (
                        value := await self._store.get_version(
                            subject.tenant_id, ref.kind, ref.object_id, ref.version
                        )
                    )
                    is not None
                ]
            )
        values = {value.reference: value for value in versions}
        if len(values) != len(versions) or values.keys() != selected.keys():
            raise RegistrySnapshotInvalid("Persisted capability dependency pin is invalid")
        for reference, expected in selected.items():
            value = values[reference]
            record = before[(reference.kind, reference.object_id)]
            if (
                value.reference.scope != record.scope
                or value.descriptor() != expected.descriptor
                or set(value.definition.dependencies) != set(expected.dependencies)
            ):
                raise RegistrySnapshotInvalid(
                    "Persisted capability dependency failed integrity checks"
                )
        after = await current_objects()

        def security_attributes(
            record: RegistryObjectRecord,
        ) -> tuple[AssetKind, UUID, AssetScope, UUID, str]:
            return record.kind, record.id, record.scope, record.owner_principal_id, record.status

        if any(security_attributes(after[key]) != security_attributes(before[key]) for key in keys):
            raise RegistrySnapshotInvalid("Current capability metadata changed during graph read")
        return MappingProxyType(
            {ref: (after[(ref.kind, ref.object_id)], values[ref]) for ref in references}
        )

    async def list_versions(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> tuple[RegistryVersion, ...]:
        record = await self.get_object(subject, kind, object_id)
        values = await self._store.list_versions(subject.tenant_id, kind, record.id)
        visible = []
        for value in values:
            try:
                await self._read_dependencies(subject, value, set(), 0)
            except AuthorizationDenied:
                continue
            visible.append(value)
        return tuple(visible)

    async def _read_dependencies(
        self,
        subject: AuthorizationSubject,
        value: RegistryVersion,
        path: set[tuple[AssetKind, UUID, UUID, int]],
        depth: int,
        seen: dict[tuple[AssetKind, UUID, UUID, int], RegistryVersion] | None = None,
    ) -> None:
        if seen is None:
            seen = {}
        identity = value.reference.identity
        if depth > 24 or identity in path or len(path) + len(seen) >= 128:
            raise RegistrySnapshotInvalid("Persisted capability dependency graph is invalid")
        path.add(identity)
        for dep in value.definition.dependencies:
            if dep.reference.kind not in NAMES or not scope_allows(
                value.reference.scope, dep.reference.scope
            ):
                raise RegistrySnapshotInvalid("Persisted capability dependency scope is invalid")
            previous = seen.get(dep.reference.identity)
            if previous is not None:
                if previous.descriptor() != dep:
                    raise RegistrySnapshotInvalid("Persisted capability dependency pin is invalid")
                continue
            record = await self.get_object(subject, dep.reference.kind, dep.reference.object_id)
            child = await self._store.get_version(
                subject.tenant_id, dep.reference.kind, record.id, dep.reference.version
            )
            if child is None or child.descriptor() != dep:
                raise RegistrySnapshotInvalid(
                    "Persisted capability dependency failed integrity checks"
                )
            await self._read_dependencies(subject, child, path, depth + 1, seen)
        path.remove(identity)
        seen[identity] = value

    async def create_version(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        object_id: UUID,
        payload: CreateRegistryVersionRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> RegistryVersion:
        record = await self._object(subject, kind, object_id)
        context, decision = await self._require(
            subject,
            kind,
            "manage",
            record.id,
            record.scope,
            record.owner_principal_id,
            record.status,
        )
        if record.status != "active" or type(expected_revision) is not int or expected_revision < 1:
            raise InvalidMutation("An active capability and positive revision are required")
        _trimmed(payload.name, payload.reason)
        if not set(payload.governance.required_actions) <= ACTION_CATALOG:
            raise InvalidMutation("Capability governance contains an unknown authorization action")
        try:
            binding = self._catalog.lookup(kind, payload.binding_id)
            dependencies = tuple(
                DependencyDescriptor(
                    asset_reference_from_contract(dep.reference),
                    dep.binding_id,
                    dep.implementation_digest,
                    dep.input_schema_checksum,
                    dep.output_schema_checksum,
                )
                for dep in payload.dependencies
            )
            self._catalog.verify_registration(binding, dependencies)
            if any(
                dep.reference.kind is kind and dep.reference.object_id == record.id
                for dep in dependencies
            ):
                raise ValueError("a capability cannot depend on another version of itself")
            await DependencyResolver(_AuthorizedDependencies(self, subject), self._catalog).resolve(
                scope=record.scope, roots=dependencies
            )
            definition = RegistryDefinition(
                payload.name,
                payload.schemas.input_schema_json,
                payload.schemas.output_schema_json,
                binding,
                canonical_object(payload.governance.model_dump(mode="json")),
                dependencies,
            )
            next_version = payload.expected_current_version + 1
            snapshot = {
                "kind": kind.value,
                "scope": record.scope.to_payload(),
                "object_id": str(record.id),
                "version": next_version,
                "definition": definition.to_payload(),
            }
            value = RegistryVersion(
                AssetVersionReference(
                    kind, record.scope, record.id, next_version, payload_checksum(snapshot)
                ),
                definition,
            )
        except (DependencyResolutionError, ValueError) as error:
            raise InvalidMutation(
                "Capability binding, schema or dependency is unavailable or invalid"
            ) from error
        return await self._store.create_version(
            context=context,
            value=value,
            expected_revision=expected_revision,
            expected_current_version=payload.expected_current_version,
            metadata=mutation_metadata(
                context,
                decision,
                Action(f"{NAMES[kind]}:manage"),
                idempotency_key,
                {
                    "operation": "create_version",
                    "kind": kind.value,
                    "object_id": str(record.id),
                    "expected_revision": expected_revision,
                    **payload.model_dump(mode="json"),
                },
                reason=payload.reason,
            ),
        )

    async def reject_unready_operation(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        object_id: UUID,
        version: int,
        *,
        operation: str,
    ) -> None:
        record = await self._object(subject, kind, object_id)
        await self._require(
            subject,
            kind,
            operation,
            record.id,
            record.scope,
            record.owner_principal_id,
            record.status,
        )
        await self.get_version(subject, kind, object_id, version)
        raise RegistryNotReady("Capability testing and publication are not ready in this stage")


class _AuthorizedDependencies:
    def __init__(self, service: RegistryService, subject: AuthorizationSubject) -> None:
        self._service, self._subject = service, subject

    async def load_authorized(self, reference: AssetVersionReference) -> ResolvedDependency | None:
        if reference.kind not in NAMES:
            return None
        record = await self._service.get_object(self._subject, reference.kind, reference.object_id)
        value = await self._service._store.get_version(
            self._subject.tenant_id, reference.kind, record.id, reference.version
        )
        if value is None:
            return None
        return ResolvedDependency(
            value.descriptor(), value.definition.dependencies, record.status == "active"
        )


def _trimmed(*values: str) -> None:
    if any(not value or value != value.strip() for value in values):
        raise InvalidMutation("Metadata must be nonblank and trimmed")


def _valid_list_grants(snapshot: AuthorizationSnapshot, action: Action) -> bool:
    try:
        valid = all(
            grant.checksum
            == policy_checksum(
                effect=grant.effect,
                actions=grant.actions,
                conditions=grant.conditions,
                schema_version=grant.schema_version,
            )
            for grant in snapshot.grants
        )
    except (TypeError, ValueError):
        return False
    return valid and any(
        grant.effect == "allow" and grant.allows_action(action.value) for grant in snapshot.grants
    )


def _page(
    records: tuple[RegistryObjectRecord, ...],
    *,
    subject: AuthorizationSubject,
    kind: AssetKind,
    limit: int,
    cursor: str | None,
) -> Page[RegistryObjectRecord]:
    if not 1 <= limit <= 100:
        raise InvalidCursor("Invalid capability page limit")
    ordered = sorted(records, key=lambda record: (record.business_key, record.id))
    start = 0
    binding = {
        "kind": kind.value,
        "tenant": str(subject.tenant_id),
        "actor": str(subject.principal_id),
    }
    if cursor is not None:
        try:
            if len(cursor) > 1024:
                raise ValueError("cursor size")
            decoded = json.loads(
                base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            )
            if (
                not isinstance(decoded, dict)
                or set(decoded) != {*binding, "after"}
                or any(decoded[key] != value for key, value in binding.items())
            ):
                raise ValueError("cursor scope")
            last = UUID(decoded["after"])
            start = next(index + 1 for index, item in enumerate(ordered) if item.id == last)
        except (ValueError, TypeError, StopIteration, KeyError) as error:
            raise InvalidCursor(
                "Cursor does not match the authorized capability collection"
            ) from error
    items = tuple(ordered[start : start + limit])
    next_cursor = None
    if items and start + limit < len(ordered):
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps({**binding, "after": str(items[-1].id)}, separators=(",", ":")).encode()
            )
            .rstrip(b"=")
            .decode()
        )
    return Page(items, len(ordered), next_cursor)
