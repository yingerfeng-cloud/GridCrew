"""Actual HTTP, File Skill and final delivery; SQL/native/IAM/blob are ports."""

from pathlib import Path

import pytest
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore

from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.integration.test_m3_publication_protocol import OwnedService

pytestmark = pytest.mark.integration


async def test_actual_HTTP_publication_receipt_survives_complete_delivery_and_reuse(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = DocumentStore(tmp_path / "full-publication", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        service = OwnedService(store, server)
        f = await PublicationExecutionFixture.create(monkeypatch, service.origin)
        await f.p.executor.execute(f.p.request)
        await f.approved()
        actual = await f.executor.execute(f.request)
        assert service.counts() == (1, 1)
        assert await f.executor.execute(f.request) == actual
        publisher = f.delivery(actual)
        delivered = await publisher.deliver(f.delivery_request)
        assert await publisher.deliver(f.delivery_request) == delivered
        version = f.p.metadata.versions[
            delivered.output_artifact_id, delivered.output_artifact_version
        ]
        manifest = TaskAgentDeliveryDocument.model_validate_json(
            f.p.blobs.data[version.object_key][0]
        )
        receipt = next(r.result for r in manifest.results if r.receipt.step_key == "publish")
        assert receipt.kind == "document_publication"
        assert receipt.facts.checksum == f.base.d.m.sources[1].checksum
        assert [r["phase"] for r in service.journal()] == ["preview", "lookup", "write"]
        with store.connect() as connection:
            assert (
                connection.execute("SELECT content FROM publications").fetchone()[0]
                == f.base.d.m.sources[1].content
            )


async def test_real_HTTP_evaluation_capture_is_rechecked_without_another_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gridcrew_tool_gateway import document_publications as gateway

    real_http = gateway._http

    class RecordingHTTP:
        fail_after_write = False

        def __init__(self) -> None:
            self.phases: list[str] = []

        async def __call__(self, permit, credential, method, path, **kwargs):  # type: ignore[no-untyped-def]
            self.phases.append(
                "preview" if path.endswith("/preview") else "lookup" if method == "GET" else "write"
            )
            return await real_http(permit, credential, method, path, **kwargs)

    store = DocumentStore(tmp_path / "evaluation-publication", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        service = OwnedService(store, server)
        transport = RecordingHTTP()
        x = await EvaluationPublicationFixture.create(
            monkeypatch, tmp_path, transport=transport, origin=service.origin
        )
        assert transport.phases == ["preview", "lookup", "write"]
        before = service.journal()
        result = await x.collect()
        assert all(p.verification == "captured_graph_verified" for p in result.publications)
        assert result.assessment == "not_scored"
        assert service.counts() == (1, 1) and service.journal() == before
        assert [r["phase"] for r in before] == ["preview", "lookup", "write"]
        with store.connect() as connection:
            assert (
                connection.execute("SELECT content FROM publications").fetchone()[0]
                == x.f.base.d.m.sources[1].content
            )
