"""Closing windows use original instance/lower fences through the existing Gateway."""

import hashlib
import os
from importlib.resources import files
from uuid import UUID

from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_journal_closings import JournalClosingWireWindow
from gridcrew_application.evaluation_journals import opening_anchors
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingPage
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.document_connector import ConnectorReadPermit
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway, journal_verifier_checksum


class SyntheticJournalCredentials:
    async def resolve(self, permit: ConnectorReadPermit) -> str | None:
        if permit.target.credential_ref != "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN":
            return None
        return os.environ.get("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")


class GatewayEvaluationJournalWindows:
    def __init__(self, gateway: ReadOnlyJournalGateway) -> None:
        self._gateway = gateway

    def verifier_checksum(self) -> str:
        return payload_checksum(
            {
                "gateway": journal_verifier_checksum(),
                "adapter": hashlib.sha256(
                    files("gridcrew_tool_gateway")
                    .joinpath("evaluation_journal_closings.py")
                    .read_bytes()
                ).hexdigest(),
            }
        )

    async def read_source(
        self,
        subject: AuthorizationSubject,
        collection_id: UUID,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        index: int,
    ) -> JournalClosingWireWindow:
        anchor, original = opening_anchors(opening)[index], opening.observations[index]
        request = JournalDiagnosticRequest(
            connector=original.request.connector,
            environment=original.request.environment,
            input=JournalPageInput(
                request_key=f"m3.eval.{collection_id.hex}.closing.{anchor.environment.object_id.hex}",
                after_document_sequence=anchor.document_sequence,
                after_publication_sequence=anchor.publication_sequence,
                expected_instance_id=anchor.instance_id,
            ),
        )
        observed = await self._gateway.read_window(subject, request)
        return JournalClosingWireWindow(
            tuple(
                EvaluationJournalClosingPage(
                    collection_id=collection_id,
                    run_id=record.snapshot.run_id,
                    run_checksum=record.receipt.checksum,
                    request=request.model_copy(update={"input": p.page.request}),
                    raw_response=p.raw_response.decode("utf-8"),
                    observed_at=p.observed_at,
                    gateway_checksum=p.verifier_checksum,
                )
                for p in observed.pages
            ),
            observed.window_checksum,
        )
