"""Historical final-delivery graph, actual output bytes and frozen locator observations.

Uses current reader rights, never live execution/collector permissions or DB locks.
"""

import asyncio
import hashlib
import json
from dataclasses import asdict
from importlib.resources import files
from uuid import uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_delivery_observations import observe_delivered_values
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_preparation import prepare_candidate_expectations
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_runtime_bindings import require_runtime_case_sources
from gridcrew_application.policy import Action
from gridcrew_application.task_delivery import (
    _facts,
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.delivery_review import DeliveryReviewOutput
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.document_publications import DocumentPublicationReceipt
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.evaluation_deliveries import (
    EvaluationCaseDeliverySources,
    ObservedDeliveryResult,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativeDeliveryFact,
    NativeDeliveryReference,
)
from gridcrew_contracts.execution import InspectTaskArtifactResult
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
from gridcrew_contracts.task_agent import task_delivery_request_checksum
from gridcrew_contracts.task_delivery import (
    TASK_DELIVERY_KIND,
    TASK_DELIVERY_SOURCE,
    TaskAgentDeliveryEvidence,
)
from gridcrew_contracts.task_delivery_reader import parse_task_delivery
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_dataset_models import (
    DatasetFixture,
    DatasetVersion,
    EvaluationDataset,
)
from gridcrew_persistence.evaluation_delivery_reads import DeliveryReads
from gridcrew_persistence.historical_task_delivery_authorizations import (
    read_delivery_authorizations,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    TaskDeliverable,
    TaskInputArtifact,
)
from gridcrew_persistence.selected_permissions import require_current_actions


def delivery_source_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_application",
                    (
                        "evaluation_delivery_observations.py",
                        "task_delivery.py",
                        "document_facts.py",
                        "delivery_review.py",
                        "evaluation_preparation.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "evaluation_deliveries.py",
                        "task_delivery.py",
                        "task_delivery_v2.py",
                        "task_delivery_v3.py",
                        "task_delivery_v4.py",
                        "task_delivery_v5.py",
                        "task_delivery_reader.py",
                        "file_inspection_v2.py",
                        "file_inspection_v3.py",
                        "document_facts.py",
                        "delivery_review.py",
                        "platform_skills.py",
                        "document_connector.py",
                    ),
                ),
                (
                    "gridcrew_persistence",
                    (
                        "evaluation_delivery_sources.py",
                        "evaluation_delivery_reads.py",
                        "evaluation_content_sources.py",
                        "file_content_v2.py",
                        "file_content_v3.py",
                        "evaluation_publication_contents.py",
                        "selected_permissions.py",
                    ),
                ),
            )
            for name in names
        }
    )


class SqlEvaluationDeliverySources:
    def __init__(self, contents: SqlEvaluationContentSources) -> None:
        self._contents = contents

    async def _dataset(
        self, session: AsyncSession, reads: DeliveryReads, record: EvaluationRunReadRecord
    ) -> EvaluationDatasetSnapshot:
        pin = record.snapshot.dataset
        tenant = reads.subject.tenant_id
        parent: EvaluationDataset = await reads.one(
            session,
            select(EvaluationDataset).where(
                EvaluationDataset.tenant_id == tenant, EvaluationDataset.id == pin.dataset_id
            ),
        )
        row: DatasetVersion = await reads.one(
            session,
            select(DatasetVersion).where(
                DatasetVersion.tenant_id == tenant,
                DatasetVersion.dataset_id == pin.dataset_id,
                DatasetVersion.version == pin.version,
            ),
        )
        snapshot = EvaluationDatasetSnapshot.model_validate(row.snapshot)
        scope = record.snapshot.scope
        if (
            (
                parent.tenant_id,
                parent.organization_id,
                parent.workspace_id,
                snapshot.tenant_id,
                snapshot.organization_id,
                snapshot.workspace_id,
            )
            != (scope.tenant_id, scope.organization_id, scope.workspace_id) * 2
            or (snapshot.dataset_id, snapshot.version, snapshot.preset_checksum, row.checksum)
            != (pin.dataset_id, pin.version, PRESET_CHECKSUM, pin.checksum)
            or payload_checksum(snapshot.model_dump(mode="json")) != pin.checksum
        ):
            raise InvalidMutation("Delivery dataset differs from the original Run pin")
        target = (
            AuthorizationRequest(
                Action.EVALUATION_READ.value, "evaluation_dataset", parent.id, reads.scope
            ),
            ResourceAttributes(parent.owner_principal_id, parent.status),
        )
        await require_current_actions(
            self._contents._inventory._authorization, reads.subject, (target,)
        )
        reads.targets.append(target)
        expected = {(v.fixture_key, v.version): v for v in evaluation_preset().fixtures}
        if len({(v.fixture_key, v.source_version) for v in snapshot.fixtures}) != 20 or {
            (v.fixture_key, v.source_version) for v in snapshot.fixtures
        } != set(expected):
            raise InvalidMutation("Delivery dataset omits or duplicates original fixtures")
        bindings = await reads.many(
            session,
            select(DatasetFixture)
            .where(
                DatasetFixture.tenant_id == tenant,
                DatasetFixture.dataset_id == pin.dataset_id,
                DatasetFixture.dataset_version == pin.version,
            )
            .order_by(DatasetFixture.fixture_key, DatasetFixture.source_version),
            20,
        )
        if {
            (
                v.fixture_key,
                v.source_version,
                v.source_registration_id,
                v.artifact_id,
                v.artifact_version,
                v.evidence_id,
            )
            for v in bindings
        } != {
            (
                v.fixture_key,
                v.source_version,
                v.source_registration_id,
                v.artifact.artifact_id,
                v.artifact.artifact_version,
                v.evidence_id,
            )
            for v in snapshot.fixtures
        } or len(bindings) != 20:
            raise InvalidMutation(
                "Delivery dataset relational bindings differ from its fixed snapshot"
            )
        for f in snapshot.fixtures:
            source = expected[f.fixture_key, f.source_version]
            if (f.checksum, f.artifact.checksum, f.size_bytes, f.media_type) != (
                source.checksum,
                source.checksum,
                source.byte_length,
                source.media_type,
            ):
                raise InvalidMutation("Delivery fixture differs from frozen source metadata")
        require_runtime_case_sources(record.snapshot, snapshot)
        return snapshot

    async def read(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        native: EvaluationCaseNativeSources,
        contents: EvaluationCaseContentSources,
    ) -> EvaluationCaseDeliverySources:
        try:
            async with asyncio.timeout(240):
                return await self._read(subject, record, native, contents)
        except TimeoutError:
            raise InvalidMutation(
                "Historical delivery collection exceeded its time bound"
            ) from None
        except ValueError:
            raise InvalidMutation(
                "Historical delivery graph contains invalid stored data"
            ) from None

    async def _read(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        native: EvaluationCaseNativeSources,
        contents: EvaluationCaseContentSources,
    ) -> EvaluationCaseDeliverySources:
        native = EvaluationCaseNativeSources.model_validate(native.model_dump())
        scope_pin = record.snapshot.scope
        if (
            record.receipt.checksum != payload_checksum(record.snapshot.model_dump(mode="json"))
            or any(
                (
                    r.target.tenant_id,
                    r.target.organization_id,
                    r.target.workspace_id,
                    r.target.task_id,
                    r.target.execution_principal_id,
                    r.target.release_checksum,
                )
                != (
                    scope_pin.tenant_id,
                    scope_pin.organization_id,
                    scope_pin.workspace_id,
                    native.task_id,
                    record.snapshot.execution_principal_id,
                    record.snapshot.candidate.checksum,
                )
                for r in native.runs
            )
            or subject.tenant_id != scope_pin.tenant_id
        ):
            raise InvalidMutation(
                "Delivery native scope or candidate differs from the original Run"
            )
        model = contents.capabilities.decisions.models
        if (
            native.runs[-1].status in {"running", "continued_as_new"}
            or (
                model.run_id,
                model.run_checksum,
                model.round_number,
                model.case_id,
                model.task_id,
                model.native_source_checksum,
            )
            != (
                native.run_id,
                native.run_checksum,
                native.round_number,
                native.case_id,
                native.task_id,
                native_model_source_checksum(native),
            )
            or (native.run_id, native.run_checksum)
            != (record.snapshot.run_id, record.receipt.checksum)
            or not any(
                (a.round, a.case_id, a.task_id)
                == (native.round_number, native.case_id, native.task_id)
                for a in record.receipt.tasks
            )
        ):
            raise InvalidMutation("Delivery sources require the same original closed case")
        if await self._contents.read(subject, native) != contents:
            raise InvalidMutation("Delivery capability sources differ from their current read")
        task = await self._contents._inventory._tasks.get_task(subject, native.task_id)
        task_stamp = hashlib.sha256(
            json.dumps(asdict(task), sort_keys=True, default=str).encode()
        ).hexdigest()
        scope = ResourceScope(
            subject.tenant_id,
            native.runs[0].target.organization_id,
            native.runs[0].target.workspace_id,
        )
        if (task.tenant_id, task.organization_id, task.workspace_id, task.employee_release_id) != (
            scope.tenant_id,
            scope.organization_id,
            scope.workspace_id,
            record.snapshot.candidate.object_id,
        ):
            raise InvalidMutation("Delivery Task belongs to another candidate or scope")
        reads = DeliveryReads(self._contents, subject, scope)
        identity = task_delivery_operation_id(subject.tenant_id, native.task_id)
        tenant, task_id = subject.tenant_id, native.task_id
        async with self._contents._inventory._sessions() as session:
            operation: ActivityOperation | None = await reads.one(
                session,
                select(ActivityOperation).where(
                    ActivityOperation.tenant_id == tenant,
                    ActivityOperation.operation_id == identity,
                ),
                required=False,
            )
            evidence = await reads.one(
                session,
                select(Evidence).where(
                    Evidence.tenant_id == tenant, Evidence.id == uuid5(identity, "evidence")
                ),
                required=False,
            )
            delivered = await reads.one(
                session,
                select(TaskDeliverable).where(
                    TaskDeliverable.tenant_id == tenant,
                    TaskDeliverable.task_id == task_id,
                    TaskDeliverable.relation_type == "agent_result",
                ),
                required=False,
            )
            if operation is not None and (
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
            ) != (
                task_id,
                "agent_delivery",
                "task",
                task_id,
                task_delivery_request_hash(tenant, task_id, native.runs[0].target.workflow_id),
            ):
                raise InvalidMutation("Delivery operation has another original business subject")
            if operation is None or operation.external_receipt is None:
                if (
                    evidence is not None
                    or delivered is not None
                    or (
                        operation is not None
                        and (
                            operation.state == "applied"
                            or operation.result_digest is not None
                            or operation.completed_run_id is not None
                        )
                    )
                    or any(
                        isinstance(a.fact, NativeDeliveryFact) and a.fact.result is not None
                        for r in native.runs
                        for a in r.activities
                    )
                    or native.runs[-1].result is not None
                ):
                    raise InvalidMutation("Delivery has orphaned or missing native/SQL facts")
                observed = None
            else:
                observed = await self._graph(
                    session, reads, record, native, contents, operation, delivered
                )
            original_authorizations = await read_delivery_authorizations(
                session, reads, task, native
            )
            await reads.recheck(session)
        if await self._contents.read(subject, native) != contents:
            raise InvalidMutation("Delivery capability sources changed after output reads")
        if (
            hashlib.sha256(
                json.dumps(
                    asdict(
                        await self._contents._inventory._tasks.get_task(subject, native.task_id)
                    ),
                    sort_keys=True,
                    default=str,
                ).encode()
            ).hexdigest()
            != task_stamp
        ):
            raise InvalidMutation("Delivery Task changed during source reads")
        async with self._contents._inventory._sessions() as session:
            await reads.recheck(session)
        attrs = ResourceAttributes(
            task.owner_principal_id, task.execution.state if task.execution else "pending"
        )
        reads.targets.extend(
            (AuthorizationRequest(action.value, kind, task.id, scope), attrs)
            for action, kind in (
                (Action.TASK_READ, "task"),
                (Action.EXECUTION_READ, "workflow_execution"),
            )
        )
        await require_current_actions(
            self._contents._inventory._authorization, subject, tuple(reads.targets)
        )
        return EvaluationCaseDeliverySources.model_validate(
            {
                "run_id": native.run_id,
                "run_checksum": native.run_checksum,
                "round_number": native.round_number,
                "case_id": native.case_id,
                "task_id": native.task_id,
                "native_source_checksum": model.native_source_checksum,
                "content_source_checksum": payload_checksum(contents.model_dump(mode="json")),
                "sql_source_checksum": reads.checksum(),
                "verifier_checksum": delivery_source_verifier_checksum(),
                "verification": "not_recorded"
                if operation is None or operation.external_receipt is None
                else "not_recheckable"
                if observed is None
                else "recorded_graph_verified",
                "effective_final_delivery": False,
                "original_authorizations": original_authorizations,
                **(observed or {}),
            }
        )

    async def _graph(
        self,
        session: AsyncSession,
        reads: DeliveryReads,
        record: EvaluationRunReadRecord,
        native: EvaluationCaseNativeSources,
        contents: EvaluationCaseContentSources,
        operation: ActivityOperation,
        delivered: TaskDeliverable | None,
    ) -> dict[str, object] | None:
        tenant, task_id = reads.subject.tenant_id, native.task_id
        identity = operation.operation_id
        evidence = await reads.evidence(session, uuid5(identity, "evidence"))
        proof = TaskAgentDeliveryEvidence.model_validate(evidence.verification_details)
        receipt = InspectTaskArtifactResult.model_validate(operation.external_receipt)
        if (
            (proof.scope, proof.task_id, proof.operation_id, proof.actor_principal_id)
            != (record.snapshot.scope, task_id, identity, record.snapshot.execution_principal_id)
            or (operation.result_digest, operation.first_run_id, operation.completed_run_id)
            != (
                payload_checksum(operation.external_receipt),
                proof.binding.run_id,
                proof.binding.run_id,
            )
            or operation.state == "claimed"
            or operation.outcome_verified_at != proof.delivered_at
        ):
            raise InvalidMutation("Delivery protected subject or original operation differs")
        if (
            evidence.tenant_id,
            evidence.organization_id,
            evidence.workspace_id,
            evidence.source_kind,
            evidence.source,
            evidence.request_id,
            evidence.service_or_model_version,
            evidence.checksum,
            evidence.verification_status,
            evidence.actor_id,
            evidence.data_time,
            evidence.created_at,
            evidence.schema_version,
        ) != (
            tenant,
            reads.scope.organization_id,
            reads.scope.workspace_id,
            TASK_DELIVERY_KIND,
            TASK_DELIVERY_SOURCE,
            str(identity),
            proof.binding.workflow_build_id,
            payload_checksum(proof.model_dump(mode="json")),
            "verified",
            proof.collector_principal_id,
            proof.delivered_at,
            proof.delivered_at,
            1,
        ):
            raise InvalidMutation("Delivery Evidence metadata or checksum differs")
        expected = NativeDeliveryReference(
            source_checksum=proof.source.checksum,
            output_artifact_id=proof.output.artifact_id,
            output_artifact_version=proof.output.artifact_version,
            output_checksum=proof.output.checksum,
            evidence_id=evidence.id,
            byte_count=proof.source_bytes,
        )
        if (
            receipt.task_id,
            receipt.operation_id,
            receipt.source_artifact_id,
            receipt.source_artifact_version,
            receipt.source_checksum,
            receipt.output_artifact_id,
            receipt.output_artifact_version,
            receipt.output_checksum,
            receipt.evidence_id,
            receipt.byte_count,
        ) != (
            task_id,
            identity,
            proof.source.artifact_id,
            proof.source.artifact_version,
            proof.source.checksum,
            expected.output_artifact_id,
            expected.output_artifact_version,
            expected.output_checksum,
            evidence.id,
            expected.byte_count,
        ):
            raise InvalidMutation("Delivery original receipt differs from its protected Evidence")
        candidates = [
            (r, a.fact)
            for r in native.runs
            for a in r.activities
            if isinstance(a.fact, NativeDeliveryFact)
            and task_delivery_request_checksum(a.fact.request) == proof.request_checksum
        ]
        if not candidates or any(
            (
                r.target.run_id,
                r.target.run_generation,
                r.target.namespace,
                r.target.workflow_id,
                r.target.workflow_build_id,
            )
            != (
                proof.binding.run_id,
                proof.binding.run_generation,
                proof.binding.namespace,
                proof.binding.workflow_id,
                proof.binding.workflow_build_id,
            )
            or f.request.plan.decision != proof.decision
            or f.request.approval != proof.approval
            or (f.result is not None and f.result != expected)
            for r, f in candidates
        ):
            raise InvalidMutation("Delivery has no matching original native request and result")
        request = candidates[0][1].request
        c = request.decision.inputs.context
        if (c.scope, c.owner_id, c.actor_principal_id, c.release, c.purpose) != (
            record.snapshot.scope,
            task_id,
            record.snapshot.execution_principal_id,
            record.snapshot.candidate,
            "evaluation",
        ):
            raise InvalidMutation(
                "Delivery original request has another candidate, purpose or scope"
            )
        if any(f.request != request for _, f in candidates):
            raise InvalidMutation("Delivery has conflicting original native requests")
        primary = await reads.one(
            session,
            select(TaskInputArtifact).where(
                TaskInputArtifact.tenant_id == tenant,
                TaskInputArtifact.task_id == task_id,
                TaskInputArtifact.input_role == "primary",
            ),
        )
        if (primary.artifact_id, primary.artifact_version) != (
            proof.source.artifact_id,
            proof.source.artifact_version,
        ) or proof.source != request.decision.inputs.input_references[0]:
            raise InvalidMutation("Delivery source is not its original Task primary input")
        source = await reads.download(proof.source, 65536)
        if source.size_bytes != proof.source_bytes:
            raise InvalidMutation("Delivery source byte count differs")
        link = await reads.one(
            session,
            select(ArtifactEvidenceLink).where(
                ArtifactEvidenceLink.tenant_id == tenant,
                ArtifactEvidenceLink.id == uuid5(identity, "link"),
            ),
        )
        artifact = await reads.one(
            session,
            select(Artifact).where(
                Artifact.tenant_id == tenant, Artifact.id == proof.output.artifact_id
            ),
        )
        version = await reads.one(
            session,
            select(ArtifactVersion).where(
                ArtifactVersion.tenant_id == tenant,
                ArtifactVersion.artifact_id == proof.output.artifact_id,
                ArtifactVersion.version == proof.output.artifact_version,
            ),
        )
        if (
            delivered is None
            or (delivered.artifact_id, delivered.artifact_version, delivered.created_at)
            != (proof.output.artifact_id, proof.output.artifact_version, proof.delivered_at)
            or (
                link.artifact_id,
                link.artifact_version,
                link.evidence_id,
                link.relation_type,
                link.created_by,
                link.created_at,
            )
            != (
                proof.output.artifact_id,
                proof.output.artifact_version,
                evidence.id,
                "supports",
                proof.collector_principal_id,
                proof.delivered_at,
            )
            or link.status not in {"active", "revoked"}
            or (artifact.business_key, artifact.created_by)
            != ("task-agent-delivery-" + identity.hex, proof.collector_principal_id)
            or version.scan_status not in {"not_scanned", "clean"}
            or (
                version.checksum,
                version.size_bytes,
                version.media_type,
                version.storage_status,
                version.created_by,
            )
            != (
                proof.output.checksum,
                proof.output_bytes,
                "application/json",
                "available",
                proof.collector_principal_id,
            )
        ):
            raise InvalidMutation("Delivery output, link or TaskDeliverable graph differs")
        downloaded = await reads.download(proof.output, 131072)
        document = parse_task_delivery(downloaded.content)
        if (
            assembly_bytes(document.model_dump(mode="json")) != downloaded.content
            or (
                document.scope,
                document.task_id,
                document.release,
                document.request_checksum,
                document.plan,
                document.approval,
            )
            != (
                record.snapshot.scope,
                task_id,
                record.snapshot.candidate,
                proof.request_checksum,
                request.plan,
                request.approval,
            )
            or {v.receipt for v in document.results} != set(request.receipts)
        ):
            raise InvalidMutation(
                "Delivery document differs from its exact original complete request"
            )
        actual_summary = {
            "profile": document.profile,
            "step_count": len(document.results),
            "tool_operations": document.tool_operations,
            "manifest_checksum": proof.output.checksum,
        }
        if receipt.content_summary != actual_summary:
            raise InvalidMutation("Delivery receipt summary differs from actual stored bytes")
        outputs = {}
        result_sources = []
        types: dict[str, type[FrozenContract]] = {
            "file_inspection_v3": FileInspectionOutputV3,
            "file_verification_v3": FileVerificationOutputV3,
            "file_inspection_v2": FileInspectionOutputV2,
            "file_verification_v2": FileVerificationOutputV2,
            "file_inspection": FileInspectionOutput,
            "file_verification": FileVerificationOutput,
            "document_read": DocumentReadOutput,
            "document_citation": DocumentCitationOutput,
            "document_publication": DocumentPublicationReceipt,
            "document_facts": DocumentFactsOutput,
            "delivery_review": DeliveryReviewOutput,
        }
        for step in document.results:
            result = step.receipt
            roots = [
                r
                for r in contents.capabilities.registrations
                if r.capability == result.capability and r.step_key == result.step_key
            ]
            if not roots:
                raise InvalidMutation("Delivery result has no original capability registration")
            known = [
                r
                for root in roots
                for r in root.results
                if r.result_id == result.execution_id
                and r.output == result.output
                and r.evidence_id == result.evidence_id
                and r.checksum == result.evidence_checksum
            ]
            pub = [
                p
                for p in contents.publications
                if p.registration_id in {r.registration_id for r in roots}
                and p.kind == "publication"
                and p.verification == "captured_graph_verified"
                and p.native_result_recorded
                and p.evidence_id == result.evidence_id
                and p.output_checksum == result.output.checksum
            ]
            uncheckable = [
                p
                for p in contents.contents
                if p.result_id == result.execution_id and p.verification == "not_recheckable"
            ]
            if (step.result.kind != "document_publication" and len(known) == 1 and uncheckable) or (
                step.result.kind == "document_publication"
                and any(
                    p.registration_id in {r.registration_id for r in roots}
                    and p.verification == "not_recheckable"
                    for p in contents.publications
                )
            ):
                return None
            if (step.result.kind == "document_publication" and len(pub) != 1) or (
                step.result.kind != "document_publication"
                and (
                    len(known) != 1
                    or not any(
                        p.result_id == result.execution_id and p.verification == "verified"
                        for p in contents.contents
                    )
                )
            ):
                raise InvalidMutation(
                    "Delivery result lacks its independently verified content graph"
                )
            raw = await reads.download(result.output, 131072)
            value = types[step.result.kind].model_validate_json(raw.content)
            if _facts(value).model_dump() != step.result.model_dump():
                raise InvalidMutation(
                    "Delivery factual summary differs from actual Tool/Skill output"
                )
            outputs[result.execution_id] = value
            result_sources.append(
                ObservedDeliveryResult(
                    result_id=result.execution_id,
                    output=result.output,
                    kind=step.result.kind,
                    inspected_file=value.artifact
                    if len(request.decision.inputs.input_references) > 2
                    and isinstance(value, (FileVerificationOutput, FileVerificationOutputV2))
                    else None,
                )
            )
        dataset = await self._dataset(session, reads, record)
        expectation = next(
            v
            for v in prepare_candidate_expectations(
                evaluation_preset(), record.snapshot.position_key
            )
            if v.case_id == native.case_id
        )
        references, facts, unmapped, missing, unobservable = observe_delivered_values(
            document, outputs, dataset, expectation
        )
        final = native.runs[-1]
        effective = (
            final.status == "completed"
            and final.result == expected
            and link.status == "active"
            and operation.state == "applied"
        )
        if final.status == "completed" and final.result != expected:
            raise InvalidMutation("Completed Task result differs from actual delivery graph")
        return {
            "effective_final_delivery": effective,
            "original_receipt": receipt,
            "output": proof.output,
            "evidence_id": evidence.id,
            "evidence_checksum": evidence.checksum,
            "result_sources": tuple(result_sources),
            "references": references,
            "facts": facts,
            "unmapped_result_ids": unmapped,
            "missing_fact_keys": missing,
            "unobservable_fact_keys": unobservable,
        }
