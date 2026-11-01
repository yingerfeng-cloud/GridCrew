"""Owned loopback HTTP/ASGI originals and actual IAM evaluator, not live privacy acceptance.

Only an ephemeral local Uvicorn server is started. IAM storage and the archive
are isolated synthetic/local ports; no original API, database, Key or model is used.
"""

import asyncio
import copy
import hashlib
import json
import os
import socket
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import Response, StreamingResponse
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.authorization_capture import (
    capture_authorizations,
    observe_authorizations,
)
from gridcrew_domain import ActorType
from gridcrew_observability.privacy_http import PrivacyHTTP


class LocalIAM:
    """Only IAM storage is a port; the actual policy/decision/capture code executes."""

    def __init__(self) -> None:
        self.tenant, self.organization, self.workspace, self.principal = (uuid4() for _ in range(4))
        self.context = ActorContext(
            self.principal,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.tenant,
            uuid4(),
            frozenset({self.organization}),
            frozenset({self.workspace}),
            correlation_id="owned-http-smoke",
            trace_id="a" * 32,
        )
        actions = ("artifact:read",)
        self.grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.WORKSPACE,
            workspace_scope=frozenset({self.workspace}),
        )
        self.allowed = True
        self.loads = 0
        self.denials: list[dict[str, Any]] = []

    async def load(self, **values: Any) -> AuthorizationSnapshot | None:
        self.loads += 1
        if (
            values["principal_id"],
            values["tenant_id"],
            values["actor_type"],
            values["authentication_method"],
        ) != (
            self.principal,
            self.tenant,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
        ):
            return None
        return AuthorizationSnapshot(
            replace(
                self.context,
                correlation_id=values["correlation_id"],
                trace_id=values["trace_id"],
            ),
            (self.grant,) if self.allowed else (),
        )

    async def record_denial(self, **values: Any) -> None:
        self.denials.append(values)


async def test_real_http_chunks_original_iam_and_closed_window_late_request(tmp_path: Path) -> None:
    iam = LocalIAM()
    authorization = AuthorizationService(iam, iam)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    original_required: list[dict[str, Any]] = []
    resource = uuid4()

    @app.get(
        "/api/v1/synthetic-data",
        operation_id="read_synthetic_stream",
        responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string"}}}}},
    )
    async def endpoint() -> Response:
        # This required capture is the existing product path; the outer HTTP
        # observer must tee the same decision without replacing or nesting it.
        with capture_authorizations() as required:
            _, decision = await authorization.authorize(
                principal_id=iam.principal,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=iam.tenant,
                request=AuthorizationRequest(
                    "artifact:read",
                    "artifact_version",
                    resource,
                    ResourceScope(iam.tenant, iam.organization, iam.workspace),
                ),
                resource=ResourceAttributes(iam.principal),
                source_fingerprint="owned-loopback-http-smoke",
                correlation_id="owned-http-smoke",
                trace_id="a" * 32,
            )
            original_required.append(required.envelope().model_dump(mode="json"))
        if not decision.allowed:
            return Response(b"denied", status_code=403, media_type="application/octet-stream")

        async def chunks() -> AsyncIterator[bytes]:
            yield b"first-"
            await asyncio.sleep(0)
            yield b"second"

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    events: list[tuple[str, dict[str, Any], bytes, Path]] = []
    exchange_finished = asyncio.Event()
    archive = tmp_path / "http-originals"
    archive.mkdir()

    def sink(kind: str, metadata: dict[str, Any], raw: bytes) -> None:
        number = len(events) + 1
        body_path = archive / f"{number:04d}.bin"
        with body_path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        with (archive / f"{number:04d}.json").open("x") as stream:
            json.dump({"kind": kind, "metadata": metadata}, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        events.append((kind, copy.deepcopy(metadata), raw, body_path))
        if kind == "http_exchange_end":
            exchange_finished.set()

    capture = PrivacyHTTP(
        app,
        sink,
        lambda: observe_authorizations(max_checks=8192),
        inventory_reader=route_inventory,
        epoch=str(uuid4()),
        source_checksum="1" * 64,
        descriptor_checksum="2" * 64,
        enabled=True,
    )
    opening = capture.open_window(str(uuid4()), "3" * 64, "4" * 64)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        listener.setblocking(False)
        address, port = listener.getsockname()
        server = uvicorn.Server(
            uvicorn.Config(
                capture,
                host=address,
                port=port,
                loop="asyncio",
                ws="none",
                lifespan="off",
                log_config=None,
                access_log=False,
                timeout_graceful_shutdown=2,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise AssertionError("owned loopback server stopped before startup")
                    await asyncio.sleep(0.005)
            async with httpx.AsyncClient(
                base_url=f"http://{address}:{port}", trust_env=False, timeout=5
            ) as client:
                response = await client.get(
                    "/api/v1/synthetic-data",
                    headers={
                        "authorization": "Bearer synthetic-header-never-archive",
                        "cookie": "synthetic-cookie-never-archive",
                    },
                )
                assert response.status_code == 200 and response.content == b"first-second"
                await asyncio.wait_for(exchange_finished.wait(), timeout=5)
                exchange_finished.clear()
                iam.allowed = False
                denied = await client.get("/api/v1/synthetic-data")
                assert denied.status_code == 403 and denied.content == b"denied"
                await asyncio.wait_for(exchange_finished.wait(), timeout=5)
                exchange_finished.clear()
                closing = capture.close_window()
                assert closing["response_capture_consistent"] and not closing["gaps"], closing
                assert not closing["scope_completeness_claimed"]
                assert [row["status"] for row in closing["exchanges"]] == [200, 403]
                first = closing["exchanges"][0]
                chunks = [
                    (row, raw, path)
                    for kind, row, raw, path in events
                    if kind == "http_response_chunk" and row["exchange_id"] == first["exchange_id"]
                ]
                assert [raw for _, raw, _ in chunks] == [b"first-", b"second", b""]
                assert [(row["start_offset"], row["end_offset"]) for row, _, _ in chunks] == [
                    (0, 6),
                    (6, 12),
                    (12, 12),
                ]
                assert first["body_eof"] and first["body_eof_sent"]
                assert first["body_bytes"] == first["archived_bytes"] == 12
                for row, raw, path in chunks:
                    assert path.read_bytes() == raw
                    assert hashlib.sha256(raw).hexdigest() == row["sha256"]
                observed = [
                    json.loads(path.read_bytes())
                    for kind, _, _, path in events
                    if kind == "http_original_authorizations"
                ]
                assert observed == original_required
                assert [value["checks"][0]["allowed"] for value in observed] == [True, False]
                assert iam.loads == 2 and len(iam.denials) == 1
                assert "synthetic-header-never-archive" not in repr(events)
                assert "synthetic-cookie-never-archive" not in repr(events)
                durable_closing = next(
                    copy.deepcopy(row) for kind, row, _, _ in events if kind == "http_closing"
                )
                assert capture.inspect_window(opening["run_id"])["response_capture_consistent"]
                iam.allowed = True
                late = await client.get("/api/v1/synthetic-data")
                assert late.status_code == 200 and late.content == b"first-second"
                await asyncio.wait_for(exchange_finished.wait(), timeout=5)
                assert next(row for kind, row, _, _ in events if kind == "http_closing") == (
                    durable_closing
                )
                current = capture.inspect_window(opening["run_id"])
                assert "http_after_window_closing" in current["gaps"]
                assert not current["response_capture_consistent"]
                assert current["observed_sequence"] == closing["closing_sequence"] + 1
                assert any(kind == "http_late_exchange" for kind, _, _, _ in events)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except TimeoutError:
                server.force_exit = True
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
