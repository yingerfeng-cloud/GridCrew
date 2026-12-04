"""Software byte fixtures verify V2 parsing and boundaries, without claiming live I/O."""

import hashlib
from dataclasses import replace
from typing import Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
)
from gridcrew_application.artifacts import (
    ArtifactDownload,
    ArtifactReadBoundary,
    ArtifactReadSource,
    ArtifactRecord,
    ArtifactVersionRecord,
)
from gridcrew_application.file_inspection_v2 import verify_file_v2
from gridcrew_application.historical_descriptors import archived_bindings
from gridcrew_application.platform_skills import PlatformSkillError
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.file_inspection_v2 import (
    FILE_SKILL_BINDING_V2,
    FILE_TOOL_BINDING_V2,
    FileInspectionOutputV2,
    FileVerificationOutputV2,
)
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.platform_skills import (
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_tool_gateway.file_inspection_v2 import (
    _inspect_file_v2,
    file_inspection_v2_bindings,
    file_inspection_v2_dependency_requirements,
)
from gridcrew_tool_gateway.platform_tools import PlatformToolError, platform_bindings
from pydantic import ValidationError


class StoredBytes:
    def __init__(self, content: bytes, media_type: str) -> None:
        self.subject = AuthorizationSubject(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4(),
            "software-fixture",
            "fixture",
            "a" * 32,
        )
        self.artifact = ArtifactRecord(
            uuid4(),
            self.subject.tenant_id,
            uuid4(),
            uuid4(),
            "fixture",
            "Fixture",
            "active",
            1,
            1,
        )
        sha = hashlib.sha256(content).hexdigest()
        self.version = ArtifactVersionRecord(
            self.artifact.id,
            1,
            "fixture",
            sha,
            len(content),
            media_type,
            "available",
            "clean",
            self.subject.principal_id,
        )
        self.downloaded = ArtifactDownload("fixture", media_type, sha, len(content), content)
        self.reads = 0
        self.bound: int | None = None
        self.deny = False

    async def get_artifact(
        self, subject: AuthorizationSubject, artifact_id: object
    ) -> ArtifactRecord:
        assert subject == self.subject and artifact_id == self.artifact.id
        if self.deny:
            raise AuthorizationDenied("software fixture denied read")
        return self.artifact

    async def list_versions(
        self, subject: AuthorizationSubject, artifact_id: object
    ) -> tuple[ArtifactVersionRecord, ...]:
        assert subject == self.subject and artifact_id == self.artifact.id
        return (self.version,)

    async def download(
        self, subject: AuthorizationSubject, artifact_id: object, version: int
    ) -> ArtifactDownload:
        assert subject == self.subject and artifact_id == self.artifact.id and version == 1
        self.reads += 1
        return self.downloaded

    async def download_bounded(
        self,
        subject: AuthorizationSubject,
        artifact_id: object,
        version: int,
        *,
        max_bytes: int,
        before_read: ArtifactReadBoundary | None = None,
    ) -> ArtifactDownload:
        self.bound = max_bytes
        if before_read is not None:

            async def check() -> ArtifactReadSource:
                return ArtifactReadSource(self.artifact, self.version)

            await before_read(check)
        return await self.download(subject, artifact_id, version)

    def request(self) -> FileInspectionInput:
        return FileInspectionInput(
            artifact=PayloadReference(
                artifact_id=self.artifact.id,
                artifact_version=1,
                checksum=self.version.checksum,
            ),
            expected_media_type=cast(
                Literal["application/json", "text/plain"], self.version.media_type
            ),
            expected_size_bytes=self.version.size_bytes,
        )


@pytest.mark.parametrize(
    ("raw", "count"),
    [
        (b'{"records":[1,2],"record_count":999}', 2),
        (b'{"records":[],"record_count":999}', 0),
        (b"[1,2,3]", 3),
        (b"[]", 0),
        (b'{"record_count":999}', None),
        (b'{"records":{"a":1}}', None),
        (b'{"nested":{"records":[1]}}', None),
        (b"null", None),
        (b"true", None),
    ],
)
async def test_only_actual_root_collections_produce_count(raw: bytes, count: int | None) -> None:
    stored = StoredBytes(raw, "application/json")
    checked = []

    async def boundary(check: object) -> None:
        checked.append(check)

    result = await _inspect_file_v2(
        cast(ArtifactService, stored),
        stored.subject,
        stored.request(),
        bounded=True,
        before_read=boundary,
    )
    assert result.record_count == count and result.json_valid is True
    assert stored.reads == 1 and stored.bound == len(raw) and len(checked) == 1

    class Tools:
        async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutputV2:
            assert request == stored.request()
            return result

    delivered = await verify_file_v2(stored.request(), Tools())
    assert delivered.record_count == count and delivered.schema_version == 2
    assert delivered.artifact == stored.request().artifact and delivered.checks[-1] == "json"


async def test_text_that_looks_like_json_does_not_acquire_json_facts() -> None:
    stored = StoredBytes(b'{"records":[1,2]}', "text/plain")
    result = await _inspect_file_v2(
        cast(ArtifactService, stored),
        stored.subject,
        stored.request(),
        bounded=False,
    )
    assert result.record_count is None and result.json_valid is None and stored.reads == 1


@pytest.mark.parametrize(
    "raw", [b"{", b'{"records":[],"records":[1]}', b'{"records":[NaN]}', b"\xff"]
)
async def test_invalid_json_and_encoding_never_publish_a_count(raw: bytes) -> None:
    stored = StoredBytes(raw, "application/json")
    with pytest.raises(PlatformToolError, match="artifact_content_contract"):
        await _inspect_file_v2(
            cast(ArtifactService, stored),
            stored.subject,
            stored.request(),
            bounded=True,
        )
    assert stored.reads == 1


@pytest.mark.parametrize("case", ["metadata", "sha", "size", "media", "denied", "inactive"])
async def test_source_integrity_and_authority_fail_closed(case: str) -> None:
    stored = StoredBytes(b'{"records":[1]}', "application/json")
    if case == "metadata":
        stored.version = replace(stored.version, checksum="0" * 64)
    request = stored.request()
    if case == "metadata":
        request = request.model_copy(
            update={"expected_size_bytes": len(stored.downloaded.content) + 1}
        )
    elif case == "sha":
        stored.downloaded = replace(stored.downloaded, content=b'{"records":[9]}')
    elif case == "size":
        stored.downloaded = replace(stored.downloaded, size_bytes=1)
    elif case == "media":
        stored.downloaded = replace(stored.downloaded, media_type="text/plain")
    elif case == "denied":
        stored.deny = True
    else:
        stored.artifact = replace(stored.artifact, status="disabled")
    with pytest.raises((PlatformToolError, AuthorizationDenied)):
        await _inspect_file_v2(cast(ArtifactService, stored), stored.subject, request, bounded=True)
    assert stored.reads == (1 if case in {"sha", "size", "media"} else 0)


@pytest.mark.parametrize(
    "case", ["size", "artifact", "format", "bool_count", "negative_count", "v1"]
)
async def test_skill_revalidates_one_exact_v2_tool_receipt(case: str) -> None:
    stored = StoredBytes(b'{"records":[1]}', "application/json")
    output = await _inspect_file_v2(
        cast(ArtifactService, stored),
        stored.subject,
        stored.request(),
        bounded=True,
    )
    changes_by_case: dict[str, dict[str, object]] = {
        "size": {"size_bytes": 123},
        "artifact": {"artifact": output.artifact.model_copy(update={"artifact_version": 2})},
        "format": {"json_valid": False},
        "bool_count": {"record_count": True},
        "negative_count": {"record_count": -1},
    }
    changes = changes_by_case.get(case, {})
    value: object = output.model_copy(update=changes)
    if case == "v1":
        value = FileInspectionOutput(
            artifact=output.artifact,
            media_type=output.media_type,
            size_bytes=output.size_bytes,
            character_count=output.character_count,
            line_count=output.line_count,
            json_valid=True,
        )

    class Tools:
        async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutputV2:
            return cast(FileInspectionOutputV2, value)

    with pytest.raises((PlatformSkillError, ValidationError)):
        await verify_file_v2(stored.request(), Tools())


def test_v2_schema_and_bindings_are_separate_from_preserved_v1_outputs() -> None:
    assert payload_checksum(FileInspectionOutput.model_json_schema()) == (
        "66e363976b25ca141233293784bc4461a83f54b6333cc6d176928852040035c2"
    )
    assert payload_checksum(FileVerificationOutput.model_json_schema()) == (
        "3c9f47bbc142c50ad87bad856914701186f58ab729d682426d71d8828183fe7d"
    )
    # The pre-b471 descriptors remain fixed historical identities. The current
    # adapter includes the later authorization fix and cannot impersonate them.
    old = {b.binding_id: b.implementation_digest for b in archived_bindings()}
    assert old["gridcrew.m3.artifact.inspect.tool.v1"] == (
        "ba5dd559bc45bff60afdcf92b6829487b86e7bbce5ea2b2fc41c86e7a200320d"
    )
    assert old["gridcrew.m3.file.verify.skill.v1"] == (
        "23ae18f62fcfe867fc74b491ad502a2f0019d601506ab010f038b47f419713c5"
    )
    current = {b.binding_id: b for b in platform_bindings()}
    for archived in (
        b
        for b in archived_bindings()
        if b.binding_id
        in {"gridcrew.m3.artifact.inspect.tool.v1", "gridcrew.m3.file.verify.skill.v1"}
    ):
        assert current[archived.binding_id].implementation_digest != archived.implementation_digest
        assert current[archived.binding_id].input_schema_checksum == archived.input_schema_checksum
        assert (
            current[archived.binding_id].output_schema_checksum == archived.output_schema_checksum
        )
    deployed = {b.binding_id: b for b in file_inspection_v2_bindings()}
    assert set(deployed) == {FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2}
    assert deployed[FILE_TOOL_BINDING_V2].output_schema_checksum == payload_checksum(
        FileInspectionOutputV2.model_json_schema()
    )
    assert deployed[FILE_SKILL_BINDING_V2].output_schema_checksum == payload_checksum(
        FileVerificationOutputV2.model_json_schema()
    )
    assert file_inspection_v2_dependency_requirements() == {
        (AssetKind.SKILL, FILE_SKILL_BINDING_V2): ((AssetKind.TOOL, FILE_TOOL_BINDING_V2),)
    }


@pytest.mark.parametrize("case", ["missing_count", "old_version", "new_as_old", "old_as_new"])
async def test_old_and_new_outputs_cannot_be_silently_reinterpreted(case: str) -> None:
    stored = StoredBytes(b'{"records":[]}', "application/json")
    output = await _inspect_file_v2(
        cast(ArtifactService, stored),
        stored.subject,
        stored.request(),
        bounded=True,
    )
    body = output.model_dump(mode="json")
    if case == "missing_count":
        del body["record_count"]
    elif case == "old_version":
        body["schema_version"] = 1
    elif case == "old_as_new":
        del body["schema_version"]
        del body["record_count"]
    parser = FileInspectionOutput if case == "new_as_old" else FileInspectionOutputV2
    with pytest.raises(ValidationError):
        parser.model_validate(body)
    assert output.record_count == 0


def test_dispatch_binding_and_version_are_explicit_and_v1_schema_stays_independent() -> None:
    old = FileToolDispatchDocument.model_json_schema()
    new = FileToolDispatchDocumentV2.model_json_schema()
    assert old["properties"]["binding_id"]["const"] == "gridcrew.m3.artifact.inspect.tool.v1"
    assert "schema_version" not in old["properties"]
    assert new["properties"]["binding_id"]["const"] == FILE_TOOL_BINDING_V2
    assert new["properties"]["schema_version"]["const"] == 2
