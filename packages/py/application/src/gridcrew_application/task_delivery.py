"""Build deterministic Task delivery bytes only from a current complete result-graph reader.

This prepares content, writes no Artifact/Evidence/Task fact, and grants no lasting permission.
A publisher must re-read the original delivery source before committing its own publication.
"""

import hashlib
from dataclasses import dataclass, field
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.delivery_review import DeliveryReviewOutput
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.document_publications import DocumentPublicationReceipt
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2, FileVerificationOutputV2
from gridcrew_contracts.file_inspection_v3 import (
    FileInspectionOutputV3,
    FileVerificationOutputV3,
)
from gridcrew_contracts.platform_skills import (
    DocumentCitationOutput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    task_delivery_request_checksum,
)
from gridcrew_contracts.task_delivery import (
    DeliveredDocumentCitation,
    DeliveredDocumentPublication,
    DeliveredDocumentRead,
    DeliveredFacts,
    DeliveredFileInspection,
    DeliveredFileVerification,
    DocumentReadFacts,
    TaskAgentDeliveryDocument,
)
from gridcrew_contracts.task_delivery_reader import DeliveryDocument
from gridcrew_contracts.task_delivery_v2 import (
    DeliveredDocumentFacts,
    TaskAgentDeliveryDocumentV2,
)
from gridcrew_contracts.task_delivery_v3 import (
    DeliveredFileInspectionV2,
    DeliveredFileVerificationV2,
    TaskAgentDeliveryDocumentV3,
)
from gridcrew_contracts.task_delivery_v4 import (
    DeliveredFileInspectionV3,
    DeliveredFileVerificationV3,
    TaskAgentDeliveryDocumentV4,
)
from gridcrew_contracts.task_delivery_v5 import DeliveredDeliveryReview, TaskAgentDeliveryDocumentV5
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from gridcrew_application.platform import InvalidMutation

_DELIVERY_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/task/agent-delivery/v1")


def task_delivery_operation_id(tenant_id: UUID, task_id: UUID) -> UUID:
    """One reversible publication per original Task, also usable before cognition starts."""
    return uuid5(_DELIVERY_NAMESPACE, f"{tenant_id}:{task_id}")


def task_delivery_request_hash(tenant_id: UUID, task_id: UUID, workflow_id: str) -> str:
    """Stable business subject; exact plan, receipts and Run are recorded separately."""
    return payload_checksum(
        {
            "profile": "gridcrew.task.agent.delivery.v1",
            "tenant_id": str(tenant_id),
            "task_id": str(task_id),
            "workflow_id": workflow_id,
        }
    )


class TaskDeliveryOutputs(Protocol):
    async def read_delivery(
        self, request: TaskAgentDeliveryRequest
    ) -> dict[str, FrozenContract]: ...


@dataclass(frozen=True, slots=True)
class TaskDeliveryContent:
    document: DeliveryDocument = field(repr=False)
    content: bytes = field(repr=False)
    checksum: str


def _facts(
    output: FrozenContract,
) -> (
    DeliveredFacts
    | DeliveredDocumentFacts
    | DeliveredFileInspectionV2
    | DeliveredFileVerificationV2
    | DeliveredFileInspectionV3
    | DeliveredFileVerificationV3
    | DeliveredDeliveryReview
):
    # Exact installed output types only; neither model-authored tags nor subclasses choose a path.
    if type(output) not in (
        FileInspectionOutput,
        FileVerificationOutput,
        FileInspectionOutputV2,
        FileInspectionOutputV3,
        FileVerificationOutputV3,
        FileVerificationOutputV2,
        DocumentReadOutput,
        DocumentCitationOutput,
        DocumentPublicationReceipt,
        DocumentFactsOutput,
        DeliveryReviewOutput,
    ):
        raise InvalidMutation("Delivery output has an unsupported capability contract")
    output = type(output).model_validate_json(output.model_dump_json(), strict=True)
    if type(output) is DeliveryReviewOutput:
        return DeliveredDeliveryReview(facts=output)
    if type(output) is FileInspectionOutputV3:
        return DeliveredFileInspectionV3(facts=output)
    if type(output) is FileVerificationOutputV3:
        return DeliveredFileVerificationV3(facts=output)
    if type(output) is FileInspectionOutputV2:
        return DeliveredFileInspectionV2(facts=output)
    if type(output) is FileVerificationOutputV2:
        return DeliveredFileVerificationV2(facts=output)
    if isinstance(output, FileInspectionOutput):
        return DeliveredFileInspection(facts=output)
    if isinstance(output, FileVerificationOutput):
        return DeliveredFileVerification(facts=output)
    if isinstance(output, DocumentCitationOutput):
        return DeliveredDocumentCitation(facts=output)
    if isinstance(output, DocumentPublicationReceipt):
        return DeliveredDocumentPublication(facts=output)
    if isinstance(output, DocumentFactsOutput):
        return DeliveredDocumentFacts(facts=output)
    assert isinstance(output, DocumentReadOutput)
    return DeliveredDocumentRead(
        facts=DocumentReadFacts.model_validate(
            output.model_dump(exclude={"content_base64", "request_key"}), strict=True
        )
    )


class TaskAgentDeliveryAssembler:
    def __init__(self, outputs: TaskDeliveryOutputs) -> None:
        self._outputs = outputs

    async def prepare(self, request: TaskAgentDeliveryRequest) -> TaskDeliveryContent:
        try:
            request = TaskAgentDeliveryRequest.model_validate_json(
                request.model_dump_json(), strict=True
            )
        except ValidationError:
            raise InvalidMutation("Delivery request violates its complete plan contract") from None
        outputs = await self._outputs.read_delivery(request)
        expected = {s.step_key: s for s in request.plan.steps}
        if set(outputs) != set(expected):
            raise InvalidMutation("Delivery outputs differ from the complete original plan")
        receipts = {r.step_key: r for r in request.receipts}
        c = request.decision.inputs.context
        try:
            fields = dict(
                scope=c.scope,
                task_id=c.owner_id,
                release=c.release,
                input_revision=c.input_revision,
                run_generation=c.run_generation,
                request_checksum=task_delivery_request_checksum(request),
                plan=request.plan,
                approval=request.approval,
                results=tuple(
                    dict(
                        receipt=receipts[key],
                        depends_on=tuple(sorted(expected[key].depends_on)),
                        result=_facts(outputs[key]).model_dump(),
                    )
                    for key in sorted(expected)
                ),
                tool_operations=sum(r.tool_operations for r in request.receipts),
            )
            document: DeliveryDocument
            if any(type(v) is DeliveryReviewOutput for v in outputs.values()):
                document = TaskAgentDeliveryDocumentV5.model_validate(fields)
            elif any(
                type(v) in {FileInspectionOutputV3, FileVerificationOutputV3}
                for v in outputs.values()
            ):
                document = TaskAgentDeliveryDocumentV4.model_validate(fields)
            elif any(
                type(v) in {FileInspectionOutputV2, FileVerificationOutputV2}
                for v in outputs.values()
            ):
                document = TaskAgentDeliveryDocumentV3.model_validate(fields)
            elif any(type(v) is DocumentFactsOutput for v in outputs.values()):
                document = TaskAgentDeliveryDocumentV2.model_validate(fields)
            else:
                document = TaskAgentDeliveryDocument.model_validate(fields)
        except ValidationError:
            raise InvalidMutation("Delivery output violates its bounded factual contract") from None
        raw = assembly_bytes(document.model_dump(mode="json"))
        if not 0 < len(raw) <= 131072:
            raise InvalidMutation("Delivery content exceeds its bounded publication size")
        return TaskDeliveryContent(document, raw, hashlib.sha256(raw).hexdigest())
