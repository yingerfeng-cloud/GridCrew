"""Complete bounded delivery operation/sidecar inventory under current reader rights."""

from uuid import uuid5

from gridcrew_application import AuthorizationRequest, InvalidMutation, ResourceAttributes
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.historical_task_delivery_authorization import (
    original_task_delivery_authorization_verifier_checksum,
    original_task_delivery_authorization_violations,
)
from gridcrew_application.task_delivery import task_delivery_operation_id
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorization,
    HistoricalDeliveryAuthorizationEntry,
    HistoricalDeliveryAuthorizationInventory,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeDeliveryFact
from gridcrew_contracts.file_tool_authorizations import CapturedFileArtifactVersion
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import task_delivery_request_checksum
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_contracts.task_delivery_authorizations import (
    TaskDeliveryAuthorizationDocument,
    TaskDeliveryAuthorizationEnvelope,
    task_delivery_authorization_checksum,
    task_delivery_authorization_identity,
    task_delivery_authorization_key,
)
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_delivery_reads import DeliveryReads, rows_checksum
from gridcrew_persistence.models import ActivityOperation, Evidence
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_delivery_authorizations import (
    KIND,
    SOURCE,
    read_task_delivery_authorization_bytes,
)


async def read_delivery_authorizations(
    session: AsyncSession,
    reads: DeliveryReads,
    task: TaskRecord,
    native: EvaluationCaseNativeSources,
) -> HistoricalDeliveryAuthorizationInventory:
    identity = task_delivery_operation_id(task.tenant_id, task.id)
    evidence_id = task_delivery_authorization_identity(identity)
    operations = await reads.many(
        session,
        select(ActivityOperation).where(
            ActivityOperation.tenant_id == task.tenant_id,
            ActivityOperation.task_id == task.id,
            ActivityOperation.operation_type == "agent_delivery",
        ),
        1,
    )
    originals = await reads.many(
        session,
        select(Evidence).where(
            Evidence.tenant_id == task.tenant_id,
            or_(
                Evidence.id == evidence_id,
                Evidence.request_id == str(evidence_id),
                (Evidence.source_kind == KIND)
                & or_(
                    Evidence.verification_details["task_id"].as_string() == str(task.id),
                    Evidence.verification_details["operation_id"].as_string() == str(identity),
                ),
            ),
        ),
        1,
    )
    if any(o.operation_id != identity for o in operations) or (
        originals and (not operations or originals[0].id != evidence_id)
    ):
        raise InvalidMutation(
            "Delivery inventory has an orphaned original operation or authorization"
        )
    pin = original_task_delivery_authorization_verifier_checksum()
    inventory = reads.contents._inventory
    entries = []
    for operation in operations:
        proof = None
        authorization = None
        if operation.external_receipt is not None:
            source = await reads.evidence(session, uuid5(identity, "evidence"))
            proof = TaskAgentDeliveryEvidence.model_validate(source.verification_details)
            if (proof.operation_id, proof.task_id, proof.scope.tenant_id) != (
                identity,
                task.id,
                task.tenant_id,
            ):
                raise InvalidMutation("Delivery proof differs from its original operation")
        reference = proof.original_authorization if proof else None
        if bool(reference) != bool(originals):
            raise InvalidMutation("Delivery original authorization is missing or orphaned")
        if reference is not None:
            assert proof is not None
            original = proof.model_copy(update={"original_authorization": None})
            row = await reads.evidence(session, evidence_id)
            document = TaskDeliveryAuthorizationDocument.model_validate(row.verification_details)
            if (
                (
                    row.source_kind,
                    row.source,
                    row.request_id,
                    row.service_or_model_version,
                    row.actor_id,
                    row.verification_status,
                    row.schema_version,
                    row.organization_id,
                    row.workspace_id,
                    row.data_time,
                    row.checksum,
                )
                != (
                    KIND,
                    SOURCE,
                    str(evidence_id),
                    proof.binding.workflow_build_id,
                    proof.collector_principal_id,
                    "verified",
                    1,
                    task.organization_id,
                    task.workspace_id,
                    proof.delivered_at,
                    task_delivery_authorization_checksum(document),
                )
                or (
                    document.tenant_id,
                    document.organization_id,
                    document.workspace_id,
                    document.task_id,
                    document.operation_id,
                    document.actor_principal_id,
                    document.collector_principal_id,
                    document.confirmed_at,
                    document.request_checksum,
                    document.delivery_checksum,
                    document.binding_checksum,
                    reference.evidence_id,
                    reference.evidence_checksum,
                )
                != (
                    task.tenant_id,
                    task.organization_id,
                    task.workspace_id,
                    task.id,
                    identity,
                    proof.actor_principal_id,
                    proof.collector_principal_id,
                    proof.delivered_at,
                    proof.request_checksum,
                    task_delivery_authorization_checksum(original),
                    task_delivery_authorization_checksum(proof.binding),
                    evidence_id,
                    row.checksum,
                )
                or document.object_key
                != task_delivery_authorization_key(inventory._environment, document)
            ):
                raise InvalidMutation("Delivery original authorization metadata differs")
            if inventory._authorization_blobs is None:
                raise InvalidMutation("Delivery private original source reader is unavailable")

            async def current() -> None:
                if await inventory._tasks.get_task(reads.subject, task.id) != task:
                    raise InvalidMutation(
                        "Delivery Task changed during original authorization reads"
                    )
                await reads.evidence_reads.recheck()
                attrs = ResourceAttributes(
                    task.owner_principal_id, task.execution.state if task.execution else "pending"
                )
                targets = tuple(reads.targets) + tuple(
                    (AuthorizationRequest(action, kind, task.id, reads.scope), attrs)
                    for action, kind in (
                        ("task:read", "task"),
                        ("execution:read", "workflow_execution"),
                    )
                )
                await require_current_actions(inventory._authorization, reads.subject, targets)

            await current()
            raw = await read_task_delivery_authorization_bytes(
                inventory._authorization_blobs,
                document.object_key,
                document.body_checksum,
                document.body_bytes,
                before_get=current,
            )
            await current()
            envelope = TaskDeliveryAuthorizationEnvelope.model_validate(
                decode_json(
                    raw,
                    max_bytes=8388608,
                    max_depth=48,
                    max_nodes=1048576,
                )
            )
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if (
                envelope.delivery != original
                or envelope.task_input_manifest != manifest
                or envelope.task_input_digest != task.input_digest
                or envelope.requester_principal_id != task.requester_principal_id
                or manifest.execution_principal_id != proof.actor_principal_id
                or len(envelope.iam.checks) != document.check_count
                or envelope.iam.evaluator_checksum != document.evaluator_checksum
            ):
                raise InvalidMutation("Delivery authorization replaces fixed Task inputs or checks")
            candidates = [
                a.fact.request
                for r in native.runs
                for a in r.activities
                if isinstance(a.fact, NativeDeliveryFact)
                and task_delivery_request_checksum(a.fact.request) == proof.request_checksum
            ]
            if not candidates or any(r != envelope.request for r in candidates):
                raise InvalidMutation("Delivery authorization lacks its original native request")
            # Independently read exact original result bytes and immutable Artifact versions.
            for result in envelope.results:
                result_evidence = await reads.evidence(session, result.evidence_id)
                if (result_evidence.checksum, result_evidence.verification_details) != (
                    result.evidence_checksum,
                    result.document.model_dump(mode="json"),
                ):
                    raise InvalidMutation("Delivery original result source differs")
            for artifact in envelope.artifacts:
                from gridcrew_contracts.assembly import PayloadReference

                artifact_pin = PayloadReference(
                    artifact_id=artifact.version.artifact_id,
                    artifact_version=artifact.version.version,
                    checksum=artifact.version.checksum,
                )
                actual, version = await reads.metadata(artifact_pin)
                if (actual.id, actual.tenant_id, actual.organization_id, actual.workspace_id) != (
                    artifact.artifact.id,
                    artifact.artifact.tenant_id,
                    artifact.artifact.organization_id,
                    artifact.artifact.workspace_id,
                ) or CapturedFileArtifactVersion.model_validate(
                    version, from_attributes=True
                ) != artifact.version:
                    raise InvalidMutation("Delivery original Artifact version source differs")
            violations = original_task_delivery_authorization_violations(
                envelope,
                request=candidates[0],
                delivery=original,
            )
            known = document.evaluator_checksum == authorization_evaluator_checksum()
            authorization = HistoricalDeliveryAuthorization(
                operation_id=identity,
                request_checksum=document.request_checksum,
                delivery_checksum=document.delivery_checksum,
                evidence_id=evidence_id,
                evidence_checksum=row.checksum,
                body_checksum=document.body_checksum,
                evaluator_checksum=document.evaluator_checksum,
                verifier_checksum=pin,
                confirmed_at=document.confirmed_at,
                check_count=document.check_count,
                replayed_check_count=document.check_count if known else 0,
                verification="original_checks_replayed" if known else "unavailable_evaluator",
                violations=violations or (),
            )
        entries.append(
            HistoricalDeliveryAuthorizationEntry(
                operation_id=identity,
                operation_checksum=rows_checksum((operation,)),
                compensated_without_attempt=(
                    operation.state == "compensated"
                    and operation.attempt_count == 0
                    and operation.outcome_verified_at is not None
                    and operation.external_receipt is None
                    and operation.result_digest is None
                    and operation.completed_run_id is None
                ),
                delivery=proof,
                authorization=authorization,
            )
        )
    return HistoricalDeliveryAuthorizationInventory(
        task_id=task.id,
        native_source_checksum=native_model_source_checksum(native),
        sql_source_checksum=reads.checksum(),
        verifier_checksum=pin,
        entries=tuple(entries),
        evidence_ids=tuple(r.id for r in originals),
    )
