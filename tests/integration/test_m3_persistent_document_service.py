"""Real independent process/HTTP/SQLite source; authority IDs are software fixtures.

No Docker, GridCrew PostgreSQL, OIDC or model request is used here. This does not
prove governed S4 SkillRun/ToolCall or registered Artifact/Evidence identities.
"""

import base64
import json
import os
import selectors
import signal
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import ActorContext, AuthenticationMethod, AuthorizationSubject
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadPermit,
    ReadOnlyDocumentGateway,
    diagnostic_request_digest,
    document_connector_binding,
)

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
PREPARATION = ROOT / "tests/fixtures/m3_parallel/synthetic_dataset.json"


@contextmanager
def source_process(
    root: Path,
    *,
    publications: bool = False,
    port: int = 0,
    journal_scope: Path | None = None,
    exclusive_owner: str | None = None,
) -> Iterator[tuple[str, subprocess.Popen[str]]]:
    command = [
        sys.executable,
        "-m",
        "gridcrew_testing.m3_documents",
        "--store",
        str(root),
        "--port",
        str(port),
        *(["--enable-publications"] if publications else []),
        *(["--journal-scope", str(journal_scope)] if journal_scope is not None else []),
        *(["--exclusive-journal-owner", exclusive_owner] if exclusive_owner is not None else []),
    ]
    process = subprocess.Popen(  # noqa: S603 -- fixed owned child, no shell/provider env
        command,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={
            "PATH": os.environ.get("PATH", ""),
            "GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN": "fixture-only",
        },
    )
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            assert selector.select(timeout=10), "Owned source process readiness timed out"
        ready = json.loads(process.stdout.readline())
        assert ready["status"] == "ready" and ready["host"] == "127.0.0.1"
        assert process.poll() is None
        yield f"http://127.0.0.1:{ready['port']}", process
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            _, errors = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()  # Only the exact child created above, never another service.
            process.communicate(timeout=5)
            raise AssertionError("Owned source process did not stop") from None
        assert process.returncode == 0, errors


def fixture_source(tmp_path: Path) -> DocumentStore:
    store = DocumentStore(tmp_path / "owned-process-source", create=True)
    store.import_preparation(PREPARATION)
    return store


class FixtureAuthority:
    """Transport double only; no database grants or registered enterprise references."""

    def __init__(self, permit: ConnectorReadPermit) -> None:
        self.permit = permit

    async def require_diagnostic_read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit:
        return self.permit


class FixtureCredentials:
    async def resolve(self, permit: ConnectorReadPermit) -> str:
        return "fixture-only"


async def gateway_read(origin: str, key: str, version: int, operation: str) -> DocumentReadOutput:
    item = next(
        value
        for value in json.loads(PREPARATION.read_text())["fixtures"]
        if value["fixture_key"] == key and value["version"] == version
    )
    tenant, actor, organization, workspace = (uuid4() for _ in range(4))
    scope = AssetScope(tenant, organization, workspace)
    contract_scope = AssetScopeContract(
        tenant_id=tenant, organization_id=organization, workspace_id=workspace
    )
    subject = AuthorizationSubject(
        actor,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        "software.authority",
        "software",
        "a" * 32,
    )
    connector = AssetVersionContract(
        kind="connector", scope=contract_scope, object_id=uuid4(), version=1, checksum="b" * 64
    )
    environment = AssetVersionContract(
        kind="connector_environment",
        scope=contract_scope,
        object_id=uuid4(),
        version=1,
        checksum="c" * 64,
    )
    request = ConnectorDiagnosticReadRequest(
        operation_key=operation,
        connector=connector,
        environment=environment,
        input=DocumentReadInput(
            document_key=key, document_version=version, expected_checksum=item["checksum"]
        ),
    )
    binding = document_connector_binding()
    permit = ConnectorReadPermit(
        ActorContext(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            uuid4(),
            correlation_id="software",
            trace_id="a" * 32,
        ),
        DependencyDescriptor(
            asset_reference_from_contract(connector),
            binding.binding_id,
            binding.implementation_digest,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ),
        asset_reference_from_contract(environment),
        ConnectorTarget(
            "software.target.v1", scope, origin, "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
        ),
        diagnostic_request_digest(request),
    )
    return await ReadOnlyDocumentGateway(
        FixtureAuthority(permit), FixtureCredentials()
    ).read_document(subject, request)


async def test_real_gateway_bytes_two_versions_and_receipt_survive_process_restart(
    tmp_path: Path,
) -> None:
    store = fixture_source(tmp_path)
    with source_process(store.path.parent) as (origin, first_process):
        first = await gateway_read(origin, "source.alpha", 1, "persistent.read.v1")
        second = await gateway_read(origin, "source.alpha", 2, "persistent.read.v2")
        assert first.checksum != second.checksum
        original = next(
            v
            for v in json.loads(PREPARATION.read_text())["fixtures"]
            if v["fixture_key"] == "source.alpha" and v["version"] == 1
        )
        assert base64.b64decode(first.content_base64) == original["content_utf8"].encode()
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            conflict = await client.get(
                origin + "/v1/documents/source.alpha/versions/2",
                headers={
                    "Authorization": "Bearer fixture-only",
                    "X-GridCrew-Request-Key": "persistent.read.v1",
                },
            )
            assert conflict.status_code == 409
    assert first_process.poll() == 0
    with source_process(store.path.parent) as (origin, second_process):
        replay = await gateway_read(origin, "source.alpha", 1, "persistent.read.v1")
        assert replay == first
        assert second_process.pid != first_process.pid
    journal = DocumentStore(store.path.parent).attempts()
    assert [row["status"] for row in journal] == [200, 200, 409, 200]
    assert journal[0]["receipt_id"] == journal[3]["receipt_id"] == str(first.receipt_id)


def test_source_refuses_credentials_bad_paths_missing_versions_and_writes(tmp_path: Path) -> None:
    store = fixture_source(tmp_path)
    with (
        source_process(store.path.parent) as (origin, _),
        httpx.Client(trust_env=False, timeout=5) as client,
    ):
        path = origin + "/v1/documents/source.alpha/versions/1"
        assert client.get(path).status_code == 401
        headers = {
            "Authorization": "Bearer fixture-only",
            "X-GridCrew-Request-Key": "source.refusal",
        }
        assert (
            client.get(
                origin + "/v1/documents/source.alpha/versions/3", headers=headers
            ).status_code
            == 404
        )
        assert client.get(path + "?latest=true", headers=headers).status_code == 400
        assert (
            client.post(path, headers=headers, json={"content": "must not write"}).status_code
            == 405
        )
    attempts = store.attempts()
    assert [row["status"] for row in attempts] == [401, 404, 400, 405]
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 20
        assert connection.execute("SELECT count(*) FROM receipts").fetchone()[0] == 0
