"""Authorized immutable runtime-policy authoring; no IAM grant or model invocation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.runtime_policies import (
    CreateRuntimePolicyObjectRequest,
    CreateRuntimePolicyVersionRequest,
    DataScopePolicyDefinition,
    RuntimePolicySnapshot,
)
from gridcrew_domain.assembly import AssetKind, AssetScope, payload_checksum
from gridcrew_domain.registry import canonical_object

from gridcrew_application.access_control import NON_DELEGABLE_ACTIONS, PolicyVersionRecord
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
    InvalidMutation,
    MutationMetadata,
    Page,
    PlatformApplicationError,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
    evaluate,
    policy_checksum,
)
from gridcrew_application.registry import _page, _valid_list_grants

POLICY_NAMES = {
    AssetKind.MODEL_POLICY: "model_policy",
    AssetKind.AUTONOMY_POLICY: "autonomy_policy",
    AssetKind.MEMORY_POLICY: "memory_policy",
    AssetKind.DATA_SCOPE_POLICY: "data_scope_policy",
    AssetKind.PROMPT: "prompt_template",
}


class RuntimePolicySnapshotInvalid(PlatformApplicationError):
    code = "GC-RUNTIME-POLICY-SNAPSHOT-INVALID"
    status_code = 500


@dataclass(frozen=True, slots=True)
class RuntimePolicyVersionRecord:
    snapshot: RuntimePolicySnapshot
    checksum: str

    def __post_init__(self) -> None:
        value = self.snapshot.model_dump(mode="json")
        canonical_object(value)
        if payload_checksum(value) != self.checksum:
            raise ValueError("runtime policy checksum mismatch")


def policy_version_from_snapshot(
    value: Mapping[str, object], checksum: str
) -> RuntimePolicyVersionRecord:
    try:
        snapshot = RuntimePolicySnapshot.model_validate(value)
        if canonical_object(dict(value)) != canonical_object(snapshot.model_dump(mode="json")):
            raise ValueError("stored policy is not its canonical typed body")
        return RuntimePolicyVersionRecord(snapshot, checksum)
    except (TypeError, ValueError) as error:
        raise RuntimePolicySnapshotInvalid(
            "Persisted runtime policy failed integrity checks"
        ) from error


class RuntimePolicyStore(Protocol):
    async def list_objects(
        self, tenant_id: UUID, kind: AssetKind
    ) -> tuple[VersionedObjectRecord, ...]: ...
    async def get_object(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> VersionedObjectRecord | None: ...
    async def scope_is_active(self, scope: AssetScope) -> bool: ...
    async def owner_is_active_human(self, tenant_id: UUID, principal_id: UUID) -> bool: ...
    async def workspace_scope(self, tenant_id: UUID, workspace_id: UUID) -> AssetScope | None: ...
    async def permission_version(
        self, tenant_id: UUID, reference: AssetVersionContract
    ) -> PolicyVersionRecord | None: ...
    async def create_object(
        self,
        *,
        context: ActorContext,
        kind: AssetKind,
        payload: CreateRuntimePolicyObjectRequest,
        metadata: MutationMetadata,
    ) -> VersionedObjectRecord: ...
    async def list_versions(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID
    ) -> tuple[RuntimePolicyVersionRecord, ...]: ...
    async def get_version(
        self, tenant_id: UUID, kind: AssetKind, object_id: UUID, version: int
    ) -> RuntimePolicyVersionRecord | None: ...
    async def create_version(
        self,
        *,
        context: ActorContext,
        value: RuntimePolicyVersionRecord,
        expected_revision: int,
        expected_current_version: int,
        metadata: MutationMetadata,
    ) -> RuntimePolicyVersionRecord: ...


class RuntimePolicyService:
    def __init__(self, authorization: AuthorizationService, store: RuntimePolicyStore) -> None:
        self._authorization, self._store = authorization, store

    async def _require(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        operation: str,
        identity: UUID,
        scope: AssetScope,
        owner: UUID,
        status: str,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                f"{POLICY_NAMES[kind]}:{operation}",
                POLICY_NAMES[kind],
                identity,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            resource=ResourceAttributes(owner, status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("The requested policy action is not allowed")
        return replace(context, trace_parent=subject.trace_parent), decision

    async def get_object(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> VersionedObjectRecord:
        record = await self._store.get_object(subject.tenant_id, kind, object_id)
        if record is None:
            raise ResourceNotFound("Runtime policy not found")
        await self._require(
            subject, kind, "read", record.id, record.scope, record.owner_principal_id, record.status
        )
        return record

    async def list_objects(
        self, subject: AuthorizationSubject, kind: AssetKind, *, limit: int, cursor: str | None
    ) -> Page[VersionedObjectRecord]:
        snapshot = await self._authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        action = Action(f"{POLICY_NAMES[kind]}:read")
        if snapshot is None or not _valid_list_grants(snapshot, action):
            raise AuthorizationDenied("Policy collection access is not allowed")
        visible = tuple(
            record
            for record in await self._store.list_objects(subject.tenant_id, kind)
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action.value,
                    POLICY_NAMES[kind],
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
        payload: CreateRuntimePolicyObjectRequest,
        *,
        idempotency_key: str,
    ) -> VersionedObjectRecord:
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
            raise InvalidMutation("An active same-tenant human owner is required")
        _trimmed(payload.name, payload.reason)
        return await self._store.create_object(
            context=context,
            kind=kind,
            payload=payload,
            metadata=mutation_metadata(
                context,
                decision,
                Action(f"{POLICY_NAMES[kind]}:manage"),
                idempotency_key,
                {"operation": "create", "kind": kind.value, **payload.model_dump(mode="json")},
                reason=payload.reason,
            ),
        )

    async def get_version(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID, version: int
    ) -> RuntimePolicyVersionRecord:
        record = await self.get_object(subject, kind, object_id)
        value = await self._store.get_version(subject.tenant_id, kind, record.id, version)
        if value is None:
            raise ResourceNotFound("Runtime policy version not found")
        await self._references(subject, record, value, granting=False)
        return value

    async def list_versions(
        self, subject: AuthorizationSubject, kind: AssetKind, object_id: UUID
    ) -> tuple[RuntimePolicyVersionRecord, ...]:
        record = await self.get_object(subject, kind, object_id)
        visible = []
        for value in await self._store.list_versions(subject.tenant_id, kind, record.id):
            try:
                await self._references(subject, record, value, granting=False)
            except AuthorizationDenied:
                continue
            visible.append(value)
        return tuple(visible)

    async def create_version(
        self,
        subject: AuthorizationSubject,
        kind: AssetKind,
        object_id: UUID,
        payload: CreateRuntimePolicyVersionRequest,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> RuntimePolicyVersionRecord:
        record = await self._store.get_object(subject.tenant_id, kind, object_id)
        if record is None:
            raise ResourceNotFound("Runtime policy not found")
        context, decision = await self._require(
            subject,
            kind,
            "manage",
            record.id,
            record.scope,
            record.owner_principal_id,
            record.status,
        )
        if payload.definition.kind != kind.value or record.status != "active":
            raise InvalidMutation("Policy kind or current status does not permit this version")
        if type(expected_revision) is not int or not 1 <= expected_revision <= 2147483646:
            raise InvalidMutation("A positive bounded revision is required")
        _trimmed(payload.reason)
        snapshot = RuntimePolicySnapshot(
            kind=payload.definition.kind,
            scope=AssetScopeContract(
                tenant_id=record.tenant_id,
                organization_id=record.organization_id,
                workspace_id=record.workspace_id,
            ),
            object_id=record.id,
            version=payload.expected_current_version + 1,
            definition=payload.definition,
        )
        value = RuntimePolicyVersionRecord(
            snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )
        await self._references(subject, record, value, granting=True)
        return await self._store.create_version(
            context=context,
            value=value,
            expected_revision=expected_revision,
            expected_current_version=payload.expected_current_version,
            metadata=mutation_metadata(
                context,
                decision,
                Action(f"{POLICY_NAMES[kind]}:manage"),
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

    async def _references(
        self,
        subject: AuthorizationSubject,
        record: VersionedObjectRecord,
        value: RuntimePolicyVersionRecord,
        *,
        granting: bool,
    ) -> None:
        definition = value.snapshot.definition
        if not isinstance(definition, DataScopePolicyDefinition):
            return
        scopes = [] if definition.workspace_ids else [record.scope]
        for workspace_id in definition.workspace_ids:
            scope = await self._store.workspace_scope(subject.tenant_id, workspace_id)
            if (
                scope is None
                or (
                    record.organization_id is not None
                    and scope.organization_id != record.organization_id
                )
                or (record.workspace_id is not None and scope.workspace_id != record.workspace_id)
            ):
                raise InvalidMutation("Data scope workspace is missing or outside its parent scope")
            await self._require(
                subject,
                record.kind,
                "manage" if granting else "read",
                workspace_id,
                scope,
                record.owner_principal_id,
                record.status,
            )
            scopes.append(scope)
        for ref in definition.permission_policies:
            if (
                ref.scope.tenant_id != subject.tenant_id
                or ref.scope.organization_id is not None
                or ref.scope.workspace_id is not None
            ):
                raise InvalidMutation("Permission policy reference has an invalid scope")
            context, decision = await self._authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                request=AuthorizationRequest(
                    Action.POLICY_READ.value,
                    "permission_policy",
                    ref.object_id,
                    ResourceScope(subject.tenant_id),
                ),
                source_fingerprint=subject.source_fingerprint,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            if context is None or not decision.allowed:
                raise AuthorizationDenied("Referenced permission policy is not readable")
            policy = await self._store.permission_version(subject.tenant_id, ref)
            if (
                policy is None
                or policy.checksum != ref.checksum
                or policy.checksum
                != policy_checksum(
                    effect=policy.effect,
                    actions=policy.actions,
                    conditions=policy.conditions,
                    schema_version=policy.schema_version,
                )
            ):
                raise InvalidMutation("Referenced permission policy is missing or damaged")
            if not granting or policy.effect != "allow":
                continue
            if NON_DELEGABLE_ACTIONS.intersection(policy.actions):
                raise AuthorizationDenied(
                    "Nondelegable administrative permissions cannot be selected"
                )
            for scope in scopes:
                for action in policy.actions:
                    grant_context, grant_decision = await self._authorization.authorize(
                        principal_id=subject.principal_id,
                        actor_type=subject.actor_type,
                        authentication_method=subject.authentication_method,
                        tenant_id=subject.tenant_id,
                        request=AuthorizationRequest(
                            action,
                            "delegated_permission",
                            scope.workspace_id or scope.organization_id or scope.tenant_id,
                            ResourceScope(
                                scope.tenant_id, scope.organization_id, scope.workspace_id
                            ),
                        ),
                        source_fingerprint=subject.source_fingerprint,
                        correlation_id=subject.correlation_id,
                        trace_id=subject.trace_id,
                    )
                    if grant_context is None or not grant_decision.allowed:
                        raise AuthorizationDenied(
                            "Cannot select an action or scope the author does not hold"
                        )


def _trimmed(*values: str) -> None:
    if any(not value or value != value.strip() for value in values):
        raise InvalidMutation("Policy metadata must be nonblank and trimmed")
