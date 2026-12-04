from uuid import uuid4

import pytest
from gridcrew_contracts.document_connector import DocumentReadInput
from pydantic import ValidationError


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("document_key", "../private"),
        ("document_key", "document/../../root"),
        ("document_key", "https://outside.invalid"),
        ("document_key", "x?token=secret"),
        ("document_version", True),
        ("document_version", 0),
        ("document_version", 2147483648),
        ("document_version", "1"),
        ("expected_checksum", "wrong"),
        ("endpoint", "http://127.0.0.1:8000"),
        ("authorization_allowed", True),
        pytest.param("credential_ref", str(uuid4()), id="credential_ref-random_uuid"),
    ],
)
def test_read_input_cannot_select_endpoint_or_bypass_bounds(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        DocumentReadInput.model_validate(
            {
                "document_key": "document.v1",
                "document_version": 1,
                "expected_checksum": "a" * 64,
                field: value,
            }
        )
