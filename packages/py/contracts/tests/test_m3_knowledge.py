from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts.knowledge import (
    CreateKnowledgeSnapshotRequest,
    KnowledgeDefinition,
    KnowledgeSourceReference,
    StoredKnowledgeItem,
)
from pydantic import ValidationError


def source() -> dict[str, object]:
    return {
        "item_key": "document.v1",
        "kind": "artifact",
        "artifact_id": str(uuid4()),
        "artifact_version": 1,
        "checksum": "a" * 64,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("artifact_id", str(UUID(int=0))),
        ("artifact_version", True),
        ("artifact_version", 0),
        ("artifact_version", "1"),
        ("artifact_id", None),
        pytest.param("evidence_id", str(uuid4()), id="evidence_id-random_uuid"),
        ("kind", "url"),
        ("kind", "evidence"),
        ("checksum", "wrong"),
        ("read_purpose", "unrestricted"),
        ("verified", True),
        ("data_time", "2026-10-13T00:00:00Z"),
        ("content", "Client cannot supply source facts"),
    ],
)
def test_source_rejects_invalid_or_client_asserted_facts(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        KnowledgeSourceReference.model_validate({**source(), field: value})


def test_evidence_reference_requires_only_its_real_identity() -> None:
    assert (
        KnowledgeSourceReference(
            item_key="receipt.v1", kind="evidence", evidence_id=uuid4(), checksum="b" * 64
        ).artifact_version
        is None
    )


@pytest.mark.parametrize("duplicate", ["key", "identity"])
def test_snapshot_rejects_duplicate_item_key_or_source(duplicate: str) -> None:
    first = source()
    second = {**first, "item_key": "second.v1", "artifact_id": str(uuid4())}
    second["item_key" if duplicate == "key" else "artifact_id"] = first[
        "item_key" if duplicate == "key" else "artifact_id"
    ]
    with pytest.raises(ValidationError):
        CreateKnowledgeSnapshotRequest.model_validate(
            {
                "metadata": {
                    "business_key": "knowledge.v1",
                    "name": "Snapshot",
                    "owner_principal_id": str(uuid4()),
                    "reason": "pin real sources",
                },
                "sources": [first, second],
            }
        )


def test_stored_manifest_requires_ordered_sources_and_aware_time() -> None:
    first = StoredKnowledgeItem.model_validate({**source(), "data_time": datetime.now(UTC)})
    second = first.model_copy(update={"item_key": "aaa.v1", "artifact_id": uuid4()})
    with pytest.raises(ValidationError):
        KnowledgeDefinition(name="Ordered", items=(first, second))
    assert KnowledgeDefinition(name="Ordered", items=(second, first)).items[0] == second
    with pytest.raises(ValidationError):
        StoredKnowledgeItem.model_validate({**source(), "data_time": "2026-10-13T00:00:00"})
