from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_domain.assembly import AssetScope


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:8000",
        "https://127.0.0.1:8000",
        "http://0.0.0.0:8000",
        "http://127.0.0.2:8000",
        "http://127.0.0.1",
        "http://127.0.0.1:80",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:8000/",
        "http://127.0.0.1:8000/path",
        "http://127.0.0.1:8000?token=x",
        "http://127.0.0.1:8000#fragment",
        "http://user:password@127.0.0.1:8000",
        "http://127.0.0.1:08000",
        " http://127.0.0.1:8000",
        "http://127.0.0.1:8000\n",
        "file:///tmp/data",
    ],
)
def test_targets_reject_noncanonical_or_unadmitted_origins(origin: str) -> None:
    with pytest.raises(ValueError):
        ConnectorTarget("document.target.v1", AssetScope(uuid4()), origin)


@pytest.mark.parametrize("deadline", [0, True, "30", 61])
def test_deadlines_are_bounded_integer_values(deadline: object) -> None:
    with pytest.raises(ValueError):
        ConnectorTarget(
            "target.v1",
            AssetScope(uuid4()),
            "http://127.0.0.1:8000",
            request_timeout_seconds=cast(int, deadline),
        )


def test_catalog_keys_are_tenant_bound_and_narrow_targets_cannot_widen_scope() -> None:
    scope = AssetScope(uuid4(), uuid4(), uuid4())
    scoped = ConnectorTarget("target.v1", scope, "http://127.0.0.1:8000")
    tenant = ConnectorTarget("tenant.v1", AssetScope(scope.tenant_id), "http://127.0.0.1:8001")
    catalog = ConnectorTargetCatalog((scoped, tenant))
    assert catalog.get(scope, "target.v1") == scoped
    assert catalog.get(scope, "tenant.v1") == tenant
    assert catalog.get(AssetScope(scope.tenant_id), "target.v1") is None
    assert catalog.get(AssetScope(uuid4()), "target.v1") is None
    assert catalog.get(AssetScope(scope.tenant_id, uuid4(), uuid4()), "target.v1") is None
    with pytest.raises(ValueError, match="duplicate"):
        ConnectorTargetCatalog((scoped, scoped))


@pytest.mark.parametrize("reference", ["env:GRIDCREW_M3_BAILIAN_API_KEY", "env:HOME", "secret:any"])
def test_document_profile_cannot_reuse_unrelated_credentials(reference: str) -> None:
    with pytest.raises(ValueError):
        ConnectorTarget("target.v1", AssetScope(uuid4()), "http://127.0.0.1:8000", reference)


def test_manifest_checksum_changes_with_protected_target_configuration() -> None:
    scope = AssetScope(uuid4())
    first = ConnectorTarget("target.v1", scope, "http://127.0.0.1:8000")
    second = ConnectorTarget("target.v1", scope, "http://127.0.0.1:8001")
    assert first.checksum != second.checksum
