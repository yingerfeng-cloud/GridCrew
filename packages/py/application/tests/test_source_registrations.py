"""Source association authorization/byte tests with explicit ports, not native storage proof."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactDownload,
    ArtifactRecord,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_application.source_registrations import (
    SourceObservationReader,
    SourceRegistrationService,
    SourceRegistrationStore,
)
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.source_registrations import RegisterSourceRequest, SourceRegistrationView
from gridcrew_domain import ActorType
from pydantic import ValidationError


class Fixture:
    def __init__(self) -> None:
        tenant, actor, organization, workspace = uuid4(), uuid4(), uuid4(), uuid4()
        self.context = ActorContext(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            uuid4(),
            correlation_id="software",
            trace_id="a" * 32,
        )
        self.subject = AuthorizationSubject(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            "software",
            "software",
            "a" * 32,
        )
        scope = AssetScopeContract(
            tenant_id=tenant, organization_id=organization, workspace_id=workspace
        )
        sha = hashlib.sha256(b"test").hexdigest()
        self.source = SourceReadView(
            id=uuid4(),
            tenant_id=tenant,
            actor_id=actor,
            operation_key="fixture.source",
            connector=AssetVersionContract(
                kind="connector", scope=scope, object_id=uuid4(), version=1, checksum="a" * 64
            ),
            environment=AssetVersionContract(
                kind="connector_environment",
                scope=scope,
                object_id=uuid4(),
                version=1,
                checksum="b" * 64,
            ),
            input=DocumentReadInput(
                document_key="fixture.document", document_version=1, expected_checksum=sha
            ),
            request_checksum="c" * 64,
            response_checksum="d" * 64,
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            media_type="text/plain",
            size_bytes=4,
            data_time=datetime.now(UTC),
            observed_at=datetime.now(UTC),
        )
        self.artifact = ArtifactRecord(
            uuid4(), tenant, organization, workspace, "fixture.artifact", "Fixture", "active", 1, 1
        )
        self.request = RegisterSourceRequest(
            source_read_id=self.source.id,
            artifact=PayloadReference(
                artifact_id=self.artifact.id, artifact_version=1, checksum=sha
            ),
        )
        self.content = ArtifactDownload("fixture.txt", "text/plain", sha, 4, b"test")
        self.denied: Action | None = None
        self.source_denied = False
        self.downloads = 0
        self.writes: list[ActorContext] = []
        self.actions: list[str] = []
        self.registration: SourceRegistrationView | None = None
        self.service = SourceRegistrationService(
            cast(AuthorizationService, self),
            cast(SourceObservationReader, SimpleNamespace(get=self.read_source)),
            cast(ArtifactService, self),
            cast(
                SourceRegistrationStore, SimpleNamespace(save=self.save, get=self.registration_get)
            ),
        )

    async def authorize(self, **kwargs: Any) -> tuple[ActorContext, AuthorizationDecision]:
        action = kwargs["request"].action
        self.actions.append(action)
        return self.context, AuthorizationDecision(
            action != self.denied, (f"software.{action}",), "software"
        )

    async def read_source(self, _: AuthorizationSubject, identity: UUID) -> SourceReadView:
        if self.source_denied:
            raise AuthorizationDenied("Source read revoked")
        assert identity == self.source.id
        return self.source

    async def get_artifact(self, _: AuthorizationSubject, identity: UUID) -> ArtifactRecord:
        assert identity == self.artifact.id
        return self.artifact

    async def download(
        self, _: AuthorizationSubject, identity: UUID, version: int
    ) -> ArtifactDownload:
        assert identity == self.artifact.id and version == 1
        self.downloads += 1
        if self.denied is Action.ARTIFACT_DOWNLOAD:
            raise AuthorizationDenied("Download revoked")
        return self.content

    async def get_evidence(self, _: AuthorizationSubject, identity: UUID) -> object:
        assert self.registration is not None and identity == self.registration.evidence_id
        return SimpleNamespace(checksum=self.request.artifact.checksum)

    async def save(
        self,
        context: ActorContext,
        source: SourceReadView,
        artifact: ArtifactRecord,
        request: RegisterSourceRequest,
    ) -> SourceRegistrationView:
        self.writes.append(context)
        if self.registration is None:
            self.registration = SourceRegistrationView(
                id=uuid4(),
                tenant_id=artifact.tenant_id,
                organization_id=artifact.organization_id,
                workspace_id=artifact.workspace_id,
                actor_id=context.principal_id,
                source_read_id=source.id,
                artifact=request.artifact,
                evidence_id=uuid4(),
                evidence_verification_status="verified",
                link_id=uuid4(),
                link_status="active",
                created_at=datetime.now(UTC),
            )
        return self.registration

    async def registration_get(
        self, tenant: UUID, actor: UUID, identity: UUID
    ) -> SourceRegistrationView | None:
        assert self.registration is not None
        return (
            self.registration
            if (tenant, actor, identity)
            == (self.registration.tenant_id, self.registration.actor_id, self.registration.id)
            else None
        )


async def test_registration_checks_bytes_and_collects_permission_versions() -> None:
    f = Fixture()
    result = await f.service.register(f.subject, f.request)
    assert result.source_read_id == f.source.id and result.artifact == f.request.artifact
    assert f.downloads == 1 and len(f.writes) == 1
    assert len(f.writes[0].policy_versions) == 3 and f.actions == [
        "evidence:create",
        "evidence:read",
        "artifact_evidence:link",
    ]
    assert await f.service.get(f.subject, result.id) == result


@pytest.mark.parametrize(
    "action",
    [
        Action.EVIDENCE_CREATE,
        Action.EVIDENCE_READ,
        Action.ARTIFACT_EVIDENCE_LINK,
        Action.ARTIFACT_DOWNLOAD,
    ],
)
async def test_independent_permissions_are_required_before_any_provenance_write(
    action: Action,
) -> None:
    f = Fixture()
    f.denied = action
    with pytest.raises(AuthorizationDenied):
        await f.service.register(f.subject, f.request)
    assert not f.writes
    if action is not Action.ARTIFACT_DOWNLOAD:
        assert f.downloads == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("content", b"fake"),
        ("media_type", "application/json"),
        ("size_bytes", 5),
        ("checksum", "0" * 64),
    ],
)
async def test_storage_bytes_and_metadata_must_match_the_server_observation(
    field: str, value: Any
) -> None:
    f = Fixture()
    f.content = replace(f.content, **{field: value})
    with pytest.raises(InvalidMutation, match="bytes"):
        await f.service.register(f.subject, f.request)
    assert not f.writes


async def test_another_workspace_or_actor_cannot_reuse_a_source_observation() -> None:
    f = Fixture()
    for altered in (
        replace(f.artifact, workspace_id=uuid4()),
        replace(f.artifact, tenant_id=uuid4()),
    ):
        original = f.artifact
        f.artifact = altered
        with pytest.raises(InvalidMutation):
            await f.service.register(f.subject, f.request)
        f.artifact = original
    f.source = f.source.model_copy(update={"actor_id": uuid4()})
    with pytest.raises(InvalidMutation):
        await f.service.register(f.subject, f.request)
    assert f.downloads == 0 and not f.writes


async def test_history_rechecks_source_access_and_does_not_download_bytes() -> None:
    f = Fixture()
    result = await f.service.register(f.subject, f.request)
    f.source_denied = True
    with pytest.raises(AuthorizationDenied):
        await f.service.get(f.subject, result.id)
    assert f.downloads == 1 and len(f.writes) == 1


def test_client_cannot_submit_a_verified_flag_or_source_receipt_instead_of_a_server_reference() -> (
    None
):
    f = Fixture()
    for field, value in (("verified", True), ("receipt_id", str(uuid4()))):
        with pytest.raises(ValidationError):
            RegisterSourceRequest.model_validate(
                {**f.request.model_dump(mode="json"), field: value}
            )
