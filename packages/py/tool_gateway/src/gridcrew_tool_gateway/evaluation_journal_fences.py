"""Bind an exclusive admission request to the original Run and opening instance."""

import hashlib
from importlib.resources import files
from uuid import UUID

from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_journals import opening_anchors
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_journal_fences import EvaluationJournalFenceObservation
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.service_fences import ServiceFenceInput, ServiceFenceRequest
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.service_fences import (
    ExclusiveSourceFenceGateway,
    source_fence_verifier_checksum,
)


class GatewayEvaluationJournalFences:
    def __init__(self, gateway: ExclusiveSourceFenceGateway) -> None:
        self._gateway = gateway

    def verifier_checksum(self) -> str:
        return payload_checksum(
            {
                "gateway": source_fence_verifier_checksum(),
                "adapter": hashlib.sha256(
                    files("gridcrew_tool_gateway")
                    .joinpath("evaluation_journal_fences.py")
                    .read_bytes()
                ).hexdigest(),
            }
        )

    async def seal_source(
        self,
        subject: AuthorizationSubject,
        collection_id: UUID,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        index: int,
    ) -> EvaluationJournalFenceObservation:
        anchor, original = opening_anchors(opening)[index], opening.observations[index]
        request = ServiceFenceRequest(
            connector=original.request.connector,
            environment=anchor.environment,
            input=ServiceFenceInput(
                request_key=f"m3.eval.{record.snapshot.run_id.hex}.seal.{anchor.environment.object_id.hex}",
                exclusive_owner=record.snapshot.run_id,
                expected_instance_id=anchor.instance_id,
                expected_scope=anchor.source_scope,
            ),
        )
        response = await self._gateway.seal(subject, request)
        return EvaluationJournalFenceObservation(
            collection_id=collection_id,
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            source_index=index,
            request=request,
            raw_response=response.raw_response.decode(),
            observed_at=response.observed_at,
            gateway_checksum=response.verifier_checksum,
        )
