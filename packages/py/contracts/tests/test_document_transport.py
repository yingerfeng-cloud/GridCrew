"""Synthetic metadata validation; these documents do not claim an actual HTTP execution."""

from datetime import UTC, datetime
from uuid import uuid4, uuid5

import pytest
from gridcrew_contracts.document_transport import DocumentTransportDocument
from pydantic import ValidationError


def body() -> dict[str, object]:
    attempt = uuid4()
    result = uuid5(attempt, "result")
    return dict(
        result_id=result,
        dispatch_id=uuid5(attempt, "dispatch"),
        registration_id=uuid4(),
        attempt_id=attempt,
        task_id=uuid4(),
        evidence_id=uuid5(result, "evidence"),
        raw_link_id=uuid5(uuid5(attempt, "document-transport"), "raw-link"),
        dispatch_checksum="a" * 64,
        raw=dict(artifact_id=uuid4(), artifact_version=1, checksum="b" * 64),
        raw_size_bytes=100,
        output_checksum="c" * 64,
        server_receipt_id=uuid4(),
        operation_key="task-document:" + str(uuid4()),
        collector_principal_id=uuid4(),
        observed_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("raw_size_bytes", True),
        ("raw_size_bytes", 98305),
        ("server_receipt_id", "00000000-0000-0000-0000-000000000000"),
        pytest.param("raw_link_id", str(uuid4()), id="raw_link_id-random_uuid"),
        pytest.param("dispatch_id", str(uuid4()), id="dispatch_id-random_uuid"),
        ("observed_at", "2026-10-16T00:00:00"),
        ("unrecognized", 1),
    ],
)
def test_transport_rejects_unbounded_unlinked_or_unversioned_metadata(
    field: str, value: object
) -> None:
    valid = body()
    assert DocumentTransportDocument.model_validate(valid).raw_size_bytes == 100
    with pytest.raises(ValidationError):
        DocumentTransportDocument.model_validate({**valid, field: value})
