"""Actual Artifact/IAM services with explicit mutable SQL/blob software ports.

The thread gate pauses the actual object read, not the service or HTTP handler.
These fixtures do not connect to a database, object server, model or auth provider.
"""

import asyncio
import hashlib
from collections.abc import Coroutine
from dataclasses import replace
from threading import Event
from typing import Any, TypeVar, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactStore,
    ArtifactVersionRecord,
)
from gridcrew_application.authorization import AuthenticationMethod, ScopeType
from gridcrew_application.policy import AuthorizationSnapshot, PolicyGrant, policy_checksum
from gridcrew_domain import ActorType

T = TypeVar("T")


class DownloadRace:
    def __init__(self, *, scan_status: str = "clean") -> None:
        self.subject = AuthorizationSubject(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4(),
            "synthetic",
            "synthetic",
            "synthetic",
        )
        self.identity, self.organization, self.workspace = uuid4(), uuid4(), uuid4()
        self.payload = b"Synthetic download sentinel; not customer data.\n"
        self.artifact: ArtifactRecord | None = ArtifactRecord(
            self.identity,
            self.subject.tenant_id,
            self.organization,
            self.workspace,
            "synthetic-download",
            "Synthetic download",
            "active",
            1,
            1,
        )
        self.version: ArtifactVersionRecord | None = ArtifactVersionRecord(
            self.identity,
            1,
            "test/private-original-object",
            hashlib.sha256(self.payload).hexdigest(),
            len(self.payload),
            "text/plain",
            "available",
            scan_status,
            self.subject.principal_id,
        )
        self.entered, self.release = Event(), Event()
        self.reads: list[tuple[str, int | None]] = []
        self.denials: list[str] = []
        self.enabled = True
        self.member = True
        self.context = ActorContext(
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
            self.subject.tenant_id,
            uuid4(),
            frozenset({self.organization}),
            frozenset({self.workspace}),
            (),
            "synthetic",
            "synthetic",
        )
        actions = ("artifact:download",)
        conditions: dict[str, object] = {"resource_status": ["active"]}
        self.grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            conditions,
            1,
            policy_checksum(effect="allow", actions=actions, conditions=conditions),
            ScopeType.TENANT,
        )
        # A tenant grant still permits the relocated scope. The service must
        # detect that the returned bytes came from the original scope itself.
        self.authorization = AuthorizationService(self, self)
        self.service = ArtifactService(
            self.authorization,
            cast(ArtifactStore, self),
            cast(ArtifactObjectStore, self),
            environment="test",
            max_upload_bytes=4096,
        )

    async def load(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> AuthorizationSnapshot | None:
        if not self.member or (principal_id, actor_type, authentication_method, tenant_id) != (
            self.subject.principal_id,
            self.subject.actor_type,
            self.subject.authentication_method,
            self.subject.tenant_id,
        ):
            return None
        return AuthorizationSnapshot(
            replace(self.context, correlation_id=correlation_id, trace_id=trace_id),
            (self.grant,) if self.enabled else (),
        )

    async def record_denial(
        self,
        *,
        context: ActorContext | None,
        category: str,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> None:
        self.denials.append(category)

    async def get_artifact(self, tenant_id: UUID, artifact_id: UUID) -> ArtifactRecord | None:
        assert (tenant_id, artifact_id) == (self.subject.tenant_id, self.identity)
        return self.artifact

    async def get_version(
        self,
        tenant_id: UUID,
        artifact_id: UUID,
        version: int,
    ) -> ArtifactVersionRecord | None:
        assert (tenant_id, artifact_id, version) == (self.subject.tenant_id, self.identity, 1)
        return self.version

    def _read(self, key: str, bound: int | None) -> bytes:
        self.reads.append((key, bound))
        assert key == "test/private-original-object"
        self.entered.set()
        if not self.release.wait(5):
            raise TimeoutError("synthetic read gate was not released")
        assert bound is None or len(self.payload) <= bound
        return self.payload

    def get_bytes(self, key: str) -> bytes:
        return self._read(key, None)

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        return self._read(key, max_bytes)

    def change(self, case: str) -> None:
        assert self.artifact is not None and self.version is not None
        if case == "revoked":
            self.enabled = False
        elif case == "membership_removed":
            self.member = False
        elif case == "artifact_missing":
            self.artifact = None
        elif case == "artifact_disabled":
            self.artifact = replace(self.artifact, status="disabled")
        elif case == "artifact_id":
            self.artifact = replace(self.artifact, id=uuid4())
        elif case == "tenant":
            self.artifact = replace(self.artifact, tenant_id=uuid4())
        elif case == "organization":
            self.artifact = replace(self.artifact, organization_id=uuid4())
        elif case == "workspace":
            self.artifact = replace(self.artifact, workspace_id=uuid4())
        elif case == "version_missing":
            self.version = None
        elif case == "version_artifact":
            self.version = replace(self.version, artifact_id=uuid4())
        elif case == "version_number":
            self.version = replace(self.version, version=2)
        elif case == "version_key":
            self.version = replace(self.version, object_key="test/another-private-object")
        elif case == "version_checksum":
            self.version = replace(self.version, checksum="0" * 64)
        elif case == "version_size":
            self.version = replace(self.version, size_bytes=len(self.payload) + 1)
        elif case == "version_media":
            self.version = replace(self.version, media_type="application/json")
        elif case == "version_creator":
            self.version = replace(self.version, created_by=uuid4())
        elif case == "storage_unavailable":
            self.version = replace(self.version, storage_status="missing")
        elif case in {"scan_blocked", "scan_failed"}:
            self.version = replace(self.version, scan_status=case.removeprefix("scan_"))
        elif case == "scan_improved":
            self.version = replace(self.version, scan_status="clean")
        elif case == "ordinary_update":
            self.artifact = replace(self.artifact, title="New title", current_version=2, version=2)
        elif case != "unchanged":
            raise AssertionError("unknown synthetic mutation")

    async def during_read(self, operation: Coroutine[Any, Any, T], change: str) -> T:
        pending = asyncio.create_task(operation)
        try:
            assert await asyncio.to_thread(self.entered.wait, 3), "actual object read never entered"
            self.change(change)
        except BaseException:
            self.release.set()
            await asyncio.gather(pending, return_exceptions=True)
            raise
        self.release.set()
        return await asyncio.wait_for(pending, 3)


REJECTED_CHANGES = (
    "revoked",
    "membership_removed",
    "artifact_missing",
    "artifact_disabled",
    "artifact_id",
    "tenant",
    "organization",
    "workspace",
    "version_missing",
    "version_artifact",
    "version_number",
    "version_key",
    "version_checksum",
    "version_size",
    "version_media",
    "version_creator",
    "storage_unavailable",
    "scan_blocked",
    "scan_failed",
)
