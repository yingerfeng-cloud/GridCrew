"""V3 uses the unchanged V2 Artifact checks plus the bounded DocumentFacts field algorithm."""

import hashlib
import json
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
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_facts import DocumentFactValue
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2
from gridcrew_contracts.file_inspection_v3 import FileInspectionInputV3, FileInspectionOutputV3
from gridcrew_domain import ActorType
from gridcrew_tool_gateway.file_inspection_v2 import file_inspection_v2_bindings
from gridcrew_tool_gateway.file_inspection_v3 import _inspect_file_v3, file_inspection_v3_bindings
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

    def request(self) -> FileInspectionInputV3:
        return FileInspectionInputV3(
            locators=("$sha256", "$byte_length"),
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
    "locators",
    [
        ("records.01.value",),
        ("records.2.value",),
        ("records.0.missing",),
        ("$record_count",),
    ],
)
async def test_missing_or_noncanonical_paths_never_supply_invented_values(
    locators: tuple[str, ...],
) -> None:
    raw = b'{"records":[{"value":3}]}' if locators != ("$record_count",) else b"{}"
    stored = StoredBytes(raw, "application/json")
    request = stored.request().model_copy(update={"locators": locators})
    with pytest.raises(PlatformToolError, match="artifact_content_contract"):
        await _inspect_file_v3(cast(ArtifactService, stored), stored.subject, request)
    assert stored.reads == 1


@pytest.mark.parametrize("raw", [b"{", b'{"records":[],"records":[1]}', b"NaN", b"\xff"])
async def test_invalid_utf8_json_and_duplicate_fields_fail_closed(raw: bytes) -> None:
    stored = StoredBytes(raw, "application/json")
    with pytest.raises(PlatformToolError, match="artifact_content_contract"):
        await _inspect_file_v3(cast(ArtifactService, stored), stored.subject, stored.request())
    assert stored.reads == 1


@pytest.mark.parametrize(
    "change",
    [
        "inactive",
        "missing_version",
        "scan",
        "storage",
        "size",
        "media",
        "sha",
        "bytes",
        "download_size",
        "download_media",
        "denied",
    ],
)
async def test_all_v2_current_artifact_checks_are_retained(change: str) -> None:
    stored = StoredBytes(b'{"records":[{"value":3}]}', "application/json")
    request = stored.request()
    if change == "inactive":
        stored.artifact = replace(stored.artifact, status="disabled")
    elif change == "missing_version":
        stored.version = replace(stored.version, version=2)
    elif change == "scan":
        stored.version = replace(stored.version, scan_status="infected")
    elif change == "storage":
        stored.version = replace(stored.version, storage_status="missing")
    elif change == "size":
        stored.version = replace(stored.version, size_bytes=99)
    elif change == "media":
        stored.version = replace(stored.version, media_type="text/plain")
    elif change == "sha":
        stored.version = replace(stored.version, checksum="0" * 64)
    elif change == "bytes":
        stored.downloaded = replace(stored.downloaded, content=b'{"records":[{"value":9}]}')
    elif change == "download_size":
        stored.downloaded = replace(stored.downloaded, size_bytes=99)
    elif change == "download_media":
        stored.downloaded = replace(stored.downloaded, media_type="text/plain")
    else:
        stored.deny = True
    with pytest.raises((PlatformToolError, AuthorizationDenied)):
        await _inspect_file_v3(cast(ArtifactService, stored), stored.subject, request)
    assert stored.reads == (1 if change in {"bytes", "download_size", "download_media"} else 0)


@pytest.mark.parametrize(
    "locators",
    [
        (),
        ("x",) * 2,
        tuple(str(i) for i in range(17)),
        ("x." * 16 + "x",),
        ("x" * 129,),
        ("$unknown",),
        ("records[-1]",),
    ],
)
def test_locator_count_depth_length_and_grammar_match_document_facts(
    locators: tuple[str, ...],
) -> None:
    request = StoredBytes(b"{}", "application/json").request()
    with pytest.raises(ValidationError):
        FileInspectionInputV3.model_validate({**request.model_dump(), "locators": locators})


@pytest.mark.parametrize("value", ['"' + "x" * 8191 + '"', '"' + "界" * 3000 + '"'])
def test_canonical_fact_value_has_both_character_and_byte_limits(value: str) -> None:
    with pytest.raises(ValueError):
        DocumentFactValue(locator="x", value_json=value)


async def test_combined_fact_payload_is_bounded_and_unrequested_fields_stay_private() -> None:
    # Five selected 7000-byte values exceed the same 32768-byte DocumentFacts bound.
    raw = json.dumps({str(i): "x" * 7000 for i in range(5)}).encode()
    stored = StoredBytes(raw, "application/json")
    request = stored.request().model_copy(update={"locators": tuple(str(i) for i in range(5))})
    with pytest.raises(PlatformToolError, match="artifact_content_contract"):
        await _inspect_file_v3(cast(ArtifactService, stored), stored.subject, request)
    raw = b'{"records":[{"value":null}],"private":"do not deliver"}'
    stored = StoredBytes(raw, "application/json")
    request = stored.request().model_copy(update={"locators": ("records.0.value",)})
    result = await _inspect_file_v3(cast(ArtifactService, stored), stored.subject, request)
    assert result.facts == (DocumentFactValue(locator="records.0.value", value_json="null"),)
    assert "do not deliver" not in result.model_dump_json() and stored.reads == 1
    with pytest.raises(ValidationError):
        FileInspectionOutputV2.model_validate(result.model_dump())
    with pytest.raises(ValidationError):
        FileInspectionOutputV3.model_validate({**result.model_dump(), "schema_version": 2})


def test_a349_v1_v2_implementation_bindings_and_schemas_remain_exactly_unchanged() -> None:
    bindings = {b.binding_id: b for b in (*platform_bindings(), *file_inspection_v2_bindings())}
    assert (
        bindings["gridcrew.m3.artifact.inspect.tool.v1"].implementation_digest
        == "8c8d8e4d4460995088d6fab74f1f31a5cb441b1e58f247c81def3369f7157359"
    )
    tool = bindings["gridcrew.m3.artifact.inspect.tool.v2"]
    assert (
        tool.implementation_digest
        == "23936d6b829054dc2ec64b96c0641c578ce03b13065cc87839eeadc5c770c25d"
    )
    assert (
        tool.input_schema_checksum
        == "6e8d5d312771f8e4e39c99b81f79824ee322e93cb62c3a1863383faea9d57f42"
    )
    assert (
        tool.output_schema_checksum
        == "cc4ea813bd73ed436b78408bd1bc4df6339ea13b01d2b4e466a194ca3daa55f6"
    )
    assert (
        bindings["gridcrew.m3.file.verify.skill.v2"].implementation_digest
        == "e520c4653ec96711537673e22bb3c92ece2fccf95825f5eb84b5fc6bd5230457"
    )
    assert len(file_inspection_v3_bindings()) == 2
