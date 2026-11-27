"""Confirm the approved formal file delivery using its native Run and protected originals."""

from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from gridcrew_api.reference_runtime import PreparedReferenceInfrastructureRuntime
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_facts import canonical_document_fact
from gridcrew_contracts.execution import TaskWorkflowResult
from gridcrew_contracts.file_inspection_v3 import FileInspectionOutputV3, FileVerificationOutputV3
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_first_business import FormalFirstBusinessApproval
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.task_delivery_reader import DeliveryDocument, parse_task_delivery
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.model_first_business import validate_formal_binding
from gridcrew_persistence.models import EmployeeRelease, Task, WorkflowExecutionChain
from gridcrew_persistence.task_agent_control_facts import (
    TaskDeliveryContext,
    delivered_facts,
    task_delivery_operation,
)
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import WorkflowExecutionStatus


def verify_file_bytes(
    artifact: DeliveryDocument, reference: PayloadReference, source: ArtifactDownload
) -> None:
    if sha256(source.content).hexdigest() != reference.checksum or source.size_bytes != len(
        source.content
    ):
        raise InvalidMutation("Formal verification source bytes differ from the selected version")
    try:
        text = source.content.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise InvalidMutation("Formal verification source is not valid UTF-8") from None
    inspected = [
        step.result.facts
        for step in artifact.results
        if step.result.kind
        in (
            "file_verification",
            "file_verification_v2",
            "file_verification_v3",
            "file_inspection",
            "file_inspection_v2",
            "file_inspection_v3",
        )
        and step.result.facts.artifact == reference
    ]
    if not inspected or any(
        (item.size_bytes, item.media_type, item.line_count)
        != (len(source.content), source.media_type, max(1, len(text.splitlines())))
        for item in inspected
    ):
        raise InvalidMutation(
            "Formal file verification differs from the source's digest, size or UTF-8 lines"
        )
    expected = {
        "$sha256": canonical_document_fact(reference.checksum),
        "$byte_length": canonical_document_fact(len(source.content)),
    }
    for item in inspected:
        if isinstance(item, (FileInspectionOutputV3, FileVerificationOutputV3)) and any(
            fact.locator in expected and expected[fact.locator] != fact.value_json
            for fact in item.facts
        ):
            raise InvalidMutation("Explicit file facts disagree with the verified source bytes")


async def verify_formal_delivery(
    runtime: PreparedReferenceInfrastructureRuntime,
    session: AsyncSession,
    subject: AuthorizationSubject,
    decision: FormalFirstBusinessApproval,
    request: ModelCallRequest,
    send: ModelSendSnapshot,
    receipt_id: UUID,
) -> dict[str, object]:
    client, window = runtime.temporal_client, send.native_window
    task = await session.get(Task, decision.task_id)
    if (
        client is None
        or window is None
        or task is None
        or task.tenant_id != decision.scope.tenant_id
    ):
        raise InvalidMutation("Formal Task execution is unavailable")
    original = await read_formal_task_binding(session, task)
    validate_formal_binding(decision, original, request)
    native = window.binding
    if (window.tenant_id, window.task_id, native.run_generation, native.workflow_id) != (
        task.tenant_id,
        task.id,
        1,
        task_workflow_id(task.tenant_id, task.id),
    ):
        raise InvalidMutation("Formal first use has another native execution")
    handle = client.get_workflow_handle(
        native.workflow_id, run_id=native.run_id, result_type=TaskWorkflowResult
    )
    description = await handle.describe(rpc_timeout=timedelta(seconds=10))
    if (description.namespace, description.id, description.run_id, description.status) != (
        native.namespace,
        native.workflow_id,
        native.run_id,
        WorkflowExecutionStatus.COMPLETED,
    ):
        raise InvalidMutation("The exact formal Task has no completed native Run")
    result = await handle.result(follow_runs=False, rpc_timeout=timedelta(seconds=10))
    release = await session.get(EmployeeRelease, decision.release_id)
    chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
    if release is None or chain is None or chain.current_run_id != native.run_id:
        raise InvalidMutation("Original formal release or native chain is unavailable")
    context = TaskDeliveryContext(task, release, original.input_manifest, chain)
    operation = await task_delivery_operation(session, context)
    facts = await delivered_facts(session, context, operation)
    if (
        operation is None
        or operation.state != "applied"
        or facts is None
        or facts.link.status != "active"
        or facts.artifact.status != "active"
    ):
        raise InvalidMutation("Formal Task has no effective committed delivery")
    doc, output = facts.proof, facts.proof.output
    protected = await runtime.artifacts.get_evidence(subject, facts.evidence.id)
    if (
        protected.checksum != facts.evidence.checksum
        or doc.binding != native
        or doc.decision.call_id != send.call_id
        or doc.decision.receipt_id != receipt_id
        or doc.original_authorization is None
        or output.artifact_id
        in {decision.goal_input.artifact_id, decision.source_input.artifact_id, protected.id}
        or (
            result.tenant_id,
            result.task_id,
            result.workflow_id,
            result.run_id,
            result.evidence_id,
            result.source_checksum,
        )
        != (
            task.tenant_id,
            task.id,
            native.workflow_id,
            native.run_id,
            protected.id,
            decision.goal_input.checksum,
        )
        or (
            result.output_artifact_id,
            result.output_artifact_version,
            result.output_checksum,
            result.byte_count,
            result.content_summary,
        )
        != (
            output.artifact_id,
            output.artifact_version,
            output.checksum,
            facts.result.byte_count,
            facts.result.content_summary,
        )
    ):
        raise InvalidMutation(
            "Formal delivery and native result differ from the original model receipt"
        )
    download = await runtime.artifacts.download_bounded(
        subject, output.artifact_id, output.artifact_version, max_bytes=131072
    )
    source = await runtime.artifacts.download_bounded(
        subject,
        decision.source_input.artifact_id,
        decision.source_input.artifact_version,
        max_bytes=65536,
    )
    artifact = parse_task_delivery(download.content)
    if (
        sha256(download.content).hexdigest() != output.checksum
        or len(download.content) != doc.output_bytes
        or artifact.task_id != task.id
        or artifact.scope != decision.scope
        or (artifact.release.object_id, artifact.release.checksum)
        != (decision.release_id, decision.candidate_checksum)
        or artifact.plan.decision != doc.decision
        or artifact.plan.disposition != "execute"
        or artifact.plan.decision.identity.input_digest != decision.input_digest
    ):
        raise InvalidMutation("Downloaded formal output differs from its original Task or source")
    verify_file_bytes(artifact, decision.source_input, source)
    return {
        "native_run_id": native.run_id,
        "publication_id": str(original.publication_id),
        "activation_event_id": str(original.activation_event_id),
        "activation_operation_id": str(original.activation_operation_id),
        "delivery": output.model_dump(mode="json"),
        "evidence_id": str(protected.id),
        "output_bytes": len(download.content),
        "source_bytes": len(source.content),
    }
