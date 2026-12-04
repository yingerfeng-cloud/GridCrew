from uuid import uuid4

import pytest
from gridcrew_contracts.connector_environments import (
    CreateConnectorEnvironmentRequest,
    ProtectedConnectorTarget,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "field", ["endpoint", "endpoint_allowlist", "credential_ref", "api_key", "passed", "published"]
)
def test_environment_request_rejects_protected_configuration_and_claims(field: str) -> None:
    body = {
        "metadata": {
            "business_key": "environment.v1",
            "name": "Fixture",
            "owner_principal_id": str(uuid4()),
            "reason": "fixture",
        },
        "target_key": "target.v1",
        "connector": {
            "reference": {
                "kind": "connector",
                "object_id": str(uuid4()),
                "scope": {"tenant_id": str(uuid4())},
                "version": 1,
                "checksum": "a" * 64,
            },
            "binding_id": "gridcrew.m3.synthetic.documents.connector.v1",
            "implementation_digest": "b" * 64,
            "input_schema_checksum": "c" * 64,
            "output_schema_checksum": "d" * 64,
        },
    }
    CreateConnectorEnvironmentRequest.model_validate(body)
    with pytest.raises(ValidationError):
        CreateConnectorEnvironmentRequest.model_validate({**body, field: True})


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:18080",
        "http://127.0.0.1:80",
        "http://127.0.0.1:18080/",
        "http://user:pass@127.0.0.1:18080",
        "https://127.0.0.1:18080",
    ],
)
def test_internal_target_contract_rejects_unadmitted_origin(origin: str) -> None:
    with pytest.raises(ValidationError):
        ProtectedConnectorTarget.model_validate(
            {
                "target_key": "target.v1",
                "scope": {"tenant_id": str(uuid4())},
                "protocol_profile": "gridcrew.synthetic.documents.http.v1",
                "binding_id": "gridcrew.m3.synthetic.documents.connector.v1",
                "endpoint_allowlist": [origin],
                "request_timeout_seconds": 30,
            }
        )
