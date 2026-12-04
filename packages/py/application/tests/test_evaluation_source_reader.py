"""Source lineage and physical-byte validation with explicit Artifact/environment ports."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ArtifactDownload,
    ArtifactService,
    InvalidMutation,
    WorkspaceRecord,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_sources import (
    EvaluationSourceProofStore,
    EvaluationSourceReader,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.evaluation import SyntheticFixture
from gridcrew_contracts.evaluation_datasets import EvaluationFixtureBinding
from gridcrew_contracts.source_registrations import SourceRegistrationView

from packages.py.application.tests.test_source_registrations import Fixture


def fixture() -> tuple[
    Fixture, EvaluationSourceReader, WorkspaceRecord, EvaluationFixtureBinding, SyntheticFixture
]:
    f = Fixture()
    expected = evaluation_preset().fixtures[0]
    f.source = f.source.model_copy(
        update={
            "input": DocumentReadInput(
                document_key=expected.fixture_key,
                document_version=expected.version,
                expected_checksum=expected.checksum,
            ),
            "size_bytes": expected.byte_length,
            "media_type": expected.media_type,
        }
    )
    artifact_ref = PayloadReference(
        artifact_id=f.artifact.id, artifact_version=1, checksum=expected.checksum
    )
    f.content = ArtifactDownload(
        "fixture.json",
        expected.media_type,
        expected.checksum,
        expected.byte_length,
        expected.content_utf8.encode(),
    )
    f.registration = SourceRegistrationView(
        id=uuid4(),
        tenant_id=f.artifact.tenant_id,
        organization_id=f.artifact.organization_id,
        workspace_id=f.artifact.workspace_id,
        actor_id=f.subject.principal_id,
        source_read_id=f.source.id,
        artifact=artifact_ref,
        evidence_id=uuid4(),
        evidence_verification_status="verified",
        link_id=uuid4(),
        link_status="active",
        created_at=datetime.now(UTC),
    )

    async def proof(_: object, __: object) -> object:
        return f.registration, f.source

    async def evidence(_: object, __: object) -> object:
        return SimpleNamespace(
            id=f.registration.evidence_id if f.registration else None,
            checksum=expected.checksum,
            verification_status="verified",
            source_kind="connector_diagnostic_read",
        )

    async def environment(_: object, __: object) -> object:
        return SimpleNamespace(
            snapshot=SimpleNamespace(
                definition=SimpleNamespace(connector=SimpleNamespace(reference=f.source.connector))
            )
        )

    reader = EvaluationSourceReader(
        cast(EvaluationSourceProofStore, SimpleNamespace(get=proof)),
        cast(
            ArtifactService,
            SimpleNamespace(
                get_artifact=f.get_artifact, get_evidence=evidence, download=f.download
            ),
        ),
        cast(ConnectorEnvironmentService, SimpleNamespace(get_version=environment)),
    )
    workspace = WorkspaceRecord(
        f.artifact.workspace_id,
        f.artifact.tenant_id,
        f.artifact.organization_id,
        "fixture.workspace",
        "Fixture",
        "active",
        1,
    )
    binding = EvaluationFixtureBinding(
        fixture_key=expected.fixture_key,
        source_version=expected.version,
        source_registration_id=f.registration.id,
    )
    return f, reader, workspace, binding, expected


async def test_authorized_non_creator_can_use_lineage_without_impersonating_creator() -> None:
    f, reader, workspace, binding, expected = fixture()
    current = replace(f.subject, principal_id=uuid4())
    result = await reader.resolve(current, workspace, binding, expected, verify_bytes=True)
    assert (
        result.source_read_id == f.source.id
        and result.artifact.checksum == expected.checksum
        and f.downloads == 1
    )


async def test_changed_bytes_are_rejected_even_if_client_metadata_claims_the_right_checksum() -> (
    None
):
    f, reader, workspace, binding, expected = fixture()
    f.content = replace(f.content, content=b"tampered")
    with pytest.raises(InvalidMutation, match="bytes"):
        await reader.resolve(f.subject, workspace, binding, expected, verify_bytes=True)


async def test_revoked_association_is_not_accepted_for_dataset_sources() -> None:
    f, reader, workspace, binding, expected = fixture()
    assert f.registration is not None
    f.registration = f.registration.model_copy(update={"link_status": "revoked"})
    with pytest.raises(InvalidMutation):
        await reader.resolve(f.subject, workspace, binding, expected, verify_bytes=True)
    assert f.downloads == 0


async def test_cross_workspace_source_is_denied_before_reading_blob() -> None:
    f, reader, workspace, binding, expected = fixture()
    with pytest.raises(InvalidMutation):
        await reader.resolve(
            f.subject, replace(workspace, id=uuid4()), binding, expected, verify_bytes=True
        )
    assert f.downloads == 0
