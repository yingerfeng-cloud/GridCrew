"""Wire identities from all original, independently rechecked capability/content facts."""

import asyncio
import hashlib

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationPriorFaultJournalReader,
    validate_prior_fault_sources,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationPriorFaultJournalSources,
    HistoricalJournalRequest,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_SEND_OPERATION,
    TaskPublicationResponseDocument,
    TaskPublicationSendDocument,
)
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewEvidence,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.evaluation_capability_sources import _rows
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources


class SqlEvaluationPriorFaultJournalRequests:
    """Bounded adapter for the controlled producer's SQL/raw-evidence reader.

    The injected reader owns actual immutable producer/CaseInput joins and raw
    Artifact/Evidence validation. It must never create observations from labels.
    Keeping this separate prevents a preparation read becoming a Task dispatch.
    """

    def __init__(self, reader: EvaluationPriorFaultJournalReader) -> None:
        self._reader = reader

    async def read_prior_faults(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> EvaluationPriorFaultJournalSources | None:
        if subject.tenant_id != record.snapshot.scope.tenant_id:
            raise InvalidMutation("Prior journal reader belongs to another Run tenant")
        try:
            async with asyncio.timeout(180):
                sources = await self._reader.read_prior_faults(subject, record)
                return validate_prior_fault_sources(record, sources) if sources else None
        except ValueError:
            raise InvalidMutation("Prior journal projection contains invalid stored data") from None
        except TimeoutError:
            raise InvalidMutation("Prior journal read exceeded its time bound") from None


class SqlEvaluationJournalRequests:
    def __init__(self, contents: SqlEvaluationContentSources) -> None:
        self._contents = contents
        self._materialization = contents._materialization

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseJournalRequests:
        try:
            async with asyncio.timeout(180):
                if self._materialization is not None:
                    return await self._materialization.root(
                        self, "journal", subject, native, lambda: self._read(subject, native)
                    )
                return await self._read(subject, native)
        except ValueError:
            raise InvalidMutation(
                "Historical journal requests contain invalid stored data"
            ) from None
        except TimeoutError:
            raise InvalidMutation(
                "Historical journal request read exceeded its time bound"
            ) from None

    async def _read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseJournalRequests:
        contents = await self._contents.read(subject, native)
        inventory = contents.capabilities
        models = inventory.decisions.models
        identity = (
            native.run_id,
            native.run_checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            native_model_source_checksum(native),
        )
        if (
            models.run_id,
            models.run_checksum,
            models.round_number,
            models.case_id,
            models.task_id,
            models.native_source_checksum,
        ) != identity:
            raise InvalidMutation("Historical journal requests belong to another native case")
        requests = []
        inventory_reader = self._contents._inventory
        async with inventory_reader._sessions() as session:
            rows = await _rows(session, subject.tenant_id, native.task_id)
            if rows.stamp() != inventory.sql_source_checksum:
                raise InvalidMutation(
                    "Historical capability rows changed before journal attribution"
                )
            for row in rows.documents:
                doc = DocumentToolDispatchDocument.model_validate(row.body)
                wire = next((r for r in rows.transports if r.dispatch_id == row.id), None)
                proof = DocumentTransportDocument.model_validate(wire.body) if wire else None
                verified = proof is not None and any(
                    c.result_id == proof.result_id
                    and c.verification == "verified"
                    and c.raw_response_checksum == proof.raw.checksum
                    for c in contents.contents
                )
                requests.append(
                    HistoricalJournalRequest(
                        dispatch_id=row.id,
                        registration_id=row.registration_id,
                        environment=doc.environment,
                        phase="document",
                        authorized_at=doc.dispatched_at,
                        request_key=doc.operation_key,
                        document_key=doc.parameters.document_key,
                        document_version=doc.parameters.document_version,
                        response_status=200 if verified else None,
                        receipt_id=proof.server_receipt_id if proof and verified else None,
                        receipt_checksum=proof.raw.checksum if proof and verified else None,
                        response_observed_at=proof.observed_at if proof and verified else None,
                        response_verification="actual_bytes_verified"
                        if verified
                        else "not_recorded",
                    )
                )
            for registration in inventory.registrations:
                if registration.kind not in {"publication", "publication_preview"}:
                    continue
                op = next(o for o in rows.operations if o.operation_id == registration.operation_id)
                saved = op.external_receipt or {}
                if registration.kind == "publication_preview":
                    if not op.attempt_count:
                        continue
                    dispatch = TaskPublicationPreviewDispatch.model_validate(saved.get("dispatch"))
                    capture = (
                        TaskPublicationPreviewEvidence.model_validate(saved["capture"])
                        if saved.get("capture") is not None
                        else None
                    )
                    verified = capture is not None and any(
                        p.registration_id == registration.registration_id
                        and p.verification == "captured_graph_verified"
                        and p.raw_checksum == capture.raw.checksum
                        for p in contents.publications
                    )
                    requests.append(
                        HistoricalJournalRequest(
                            dispatch_id=op.operation_id,
                            registration_id=registration.registration_id,
                            environment=dispatch.intent.environment,
                            phase="preview",
                            authorized_at=dispatch.dispatched_at,
                            operation_id=dispatch.intent.operation_id,
                            intent_checksum=dispatch.intent.checksum,
                            response_status=200 if verified else None,
                            receipt_id=capture.preview.receipt_id if capture and verified else None,
                            receipt_checksum=publication_checksum(capture.preview)
                            if capture and verified
                            else None,
                            response_observed_at=capture.received_at
                            if capture and verified
                            else None,
                            response_verification="actual_bytes_verified"
                            if verified
                            else "not_recorded",
                        )
                    )
                    continue
                intent = DocumentPublicationIntent.model_validate(saved.get("intent"))
                for send_row in rows.operations:
                    if send_row.operation_type != PUBLICATION_SEND_OPERATION:
                        continue
                    send_saved = send_row.external_receipt or {}
                    send = TaskPublicationSendDocument.model_validate(send_saved.get("dispatch"))
                    if send.registration_operation_id != registration.operation_id:
                        continue
                    actual = next(
                        d for d in inventory.dispatches if d.dispatch_id == send_row.operation_id
                    )
                    response = (
                        TaskPublicationResponseDocument.model_validate(send_saved["response"])
                        if send_saved.get("response") is not None
                        else None
                    )
                    if response and (actual.response_checksum, actual.response_bytes) != (
                        hashlib.sha256(response.raw_response).hexdigest(),
                        len(response.raw_response),
                    ):
                        raise InvalidMutation(
                            "Journal request response differs from validated HTTP bytes"
                        )
                    receipt = (
                        DocumentPublicationReceipt.model_validate(
                            decode_json(response.raw_response, max_bytes=8192)
                        )
                        if response and response.status == 200
                        else None
                    )
                    requests.append(
                        HistoricalJournalRequest(
                            dispatch_id=send_row.operation_id,
                            registration_id=registration.registration_id,
                            environment=intent.environment,
                            phase=send.phase,
                            authorized_at=send.authorized_at,
                            operation_id=intent.operation_id,
                            intent_checksum=intent.checksum,
                            expected_content_checksum=intent.parameters.source.checksum,
                            response_status=response.status if response else None,
                            receipt_id=receipt.receipt_id if receipt else None,
                            receipt_checksum=publication_checksum(receipt) if receipt else None,
                            response_observed_at=response.observed_at if response else None,
                            response_verification="actual_bytes_verified"
                            if response
                            else "not_recorded",
                        )
                    )
            expected = {
                d.dispatch_id
                for d in inventory.dispatches
                if d.kind
                in {"document", "publication_preview", "publication_lookup", "publication_write"}
            }
            if {r.dispatch_id for r in requests} != expected or len(requests) != len(expected):
                raise InvalidMutation(
                    "Journal attribution omits or duplicates original HTTP dispatches"
                )
            if (
                await _rows(session, subject.tenant_id, native.task_id)
            ).stamp() != inventory.sql_source_checksum:
                raise InvalidMutation(
                    "Historical capability rows changed during journal attribution"
                )
        if await self._contents.read(subject, native) != contents:
            raise InvalidMutation("Historical content changed after journal attribution")
        return EvaluationCaseJournalRequests(
            run_id=native.run_id,
            run_checksum=native.run_checksum,
            round_number=native.round_number,
            case_id=native.case_id,
            task_id=native.task_id,
            native_source_checksum=identity[-1],
            sql_source_checksum=inventory.sql_source_checksum,
            content_source_checksum=payload_checksum(contents.model_dump(mode="json")),
            requests=tuple(sorted(requests, key=lambda r: (r.authorized_at, str(r.dispatch_id)))),
            tool_registration_ids=tuple(
                r.registration_id for r in inventory.registrations if r.kind != "skill_run"
            ),
            unverified_registration_ids=tuple(
                sorted(
                    {
                        r.registration_id
                        for r in inventory.registrations
                        if (
                            r.kind in {"publication", "publication_preview"}
                            and not any(
                                p.registration_id == r.registration_id
                                and p.verification == "captured_graph_verified"
                                for p in contents.publications
                            )
                        )
                        or any(
                            c.verification != "verified"
                            and any(z.result_id == c.result_id for z in r.results)
                            for c in contents.contents
                        )
                    }
                )
            ),
            unregistered_native_activities=sum(
                not a.registration_ids for a in inventory.native_activities
            ),
        )
