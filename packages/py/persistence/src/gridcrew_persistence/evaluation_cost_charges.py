"""Historical confirmed statements under the actual reader, never collector impersonation."""

import hashlib
import json
from datetime import UTC, datetime

from gridcrew_application import InvalidMutation
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_costs import HistoricalBillingEntry, HistoricalModelCharge
from gridcrew_contracts.evaluation_models import HistoricalModelCall
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_charges import ModelChargeStatement
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.evaluation_cost_reads import CostReads
from gridcrew_persistence.evaluation_model_sources import _Rows
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetSettlement
from gridcrew_persistence.model_charges import charge_document
from gridcrew_persistence.model_observation_documents import request_id_checksum
from gridcrew_persistence.models import Artifact, ArtifactEvidenceLink, ArtifactVersion


async def historical_charge(
    state: CostReads,
    session: AsyncSession,
    rows: _Rows,
    call: HistoricalModelCall,
    request: ModelCallRequest,
    reservation: ModelBudgetReservation,
    settlement: ModelBudgetSettlement,
) -> HistoricalModelCharge:
    if settlement.evidence_id is None:
        raise InvalidMutation("Actual cost needs its protected account statement source")
    evidence = await state.evidence(session, settlement.evidence_id)
    assert evidence is not None
    doc = charge_document(evidence)
    c = request.context
    if (
        doc.scope,
        doc.task_id,
        doc.call_id,
        doc.operation_id,
        doc.reservation_id,
        doc.request_hash,
        doc.kind,
        doc.amount_cny,
        evidence.checksum,
    ) != (
        c.scope,
        c.owner_id,
        call.call_id,
        call.operation_id,
        reservation.id,
        call.request_hash,
        settlement.kind,
        settlement.amount,
        settlement.proof_hash,
    ) or (
        settlement.tenant_id != c.scope.tenant_id
        or settlement.reservation_id != reservation.id
        or settlement.created_at is None
        or not doc.confirmed_at <= settlement.created_at <= datetime.now(UTC)
        or doc.collector_principal_id == c.actor_principal_id
    ):
        raise InvalidMutation("Historical actual charge differs from its original settlement")
    pin = doc.statement
    await state.artifact(pin.artifact_id)
    parent = await state.one(
        session,
        select(Artifact).where(
            Artifact.tenant_id == c.scope.tenant_id, Artifact.id == pin.artifact_id
        ),
    )
    version = await state.one(
        session,
        select(ArtifactVersion).where(
            ArtifactVersion.tenant_id == c.scope.tenant_id,
            ArtifactVersion.artifact_id == pin.artifact_id,
            ArtifactVersion.version == pin.artifact_version,
        ),
    )
    link = await state.one(
        session,
        select(ArtifactEvidenceLink).where(
            ArtifactEvidenceLink.tenant_id == c.scope.tenant_id,
            ArtifactEvidenceLink.artifact_id == pin.artifact_id,
            ArtifactEvidenceLink.artifact_version == pin.artifact_version,
            ArtifactEvidenceLink.evidence_id == evidence.id,
            ArtifactEvidenceLink.status == "active",
            ArtifactEvidenceLink.relation_type == "supports",
        ),
    )
    if (
        parent.workspace_id,
        parent.status,
        parent.created_by,
        version.checksum,
        version.size_bytes,
        version.media_type,
        version.storage_status,
        version.scan_status,
        version.created_by,
        link.created_by,
    ) != (
        c.scope.workspace_id,
        "active",
        doc.collector_principal_id,
        pin.checksum,
        doc.statement_bytes,
        "application/json",
        "available",
        "clean",
        doc.collector_principal_id,
        doc.collector_principal_id,
    ):
        raise InvalidMutation("Historical statement metadata or original supports link differs")
    downloaded = await state.models._artifacts.download_bounded(
        state.subject, pin.artifact_id, pin.artifact_version, max_bytes=doc.statement_bytes
    )
    statement = ModelChargeStatement.model_validate_json(downloaded.content, strict=True)
    if (
        downloaded.checksum,
        downloaded.size_bytes,
        downloaded.media_type,
        hashlib.sha256(downloaded.content).hexdigest(),
    ) != (pin.checksum, doc.statement_bytes, "application/json", pin.checksum) or (
        assembly_bytes(statement.model_dump(mode="json")) != downloaded.content
        or (
            statement.scope,
            statement.task_id,
            statement.call_id,
            statement.operation_id,
            statement.reservation_id,
            statement.request_hash,
            statement.currency,
            statement.confirmed_at,
            statement.amount_cny,
            tuple(sorted(e.entry_key for e in statement.entries)),
        )
        != (
            doc.scope,
            doc.task_id,
            doc.call_id,
            doc.operation_id,
            doc.reservation_id,
            doc.request_hash,
            doc.currency,
            doc.confirmed_at,
            doc.amount_cny,
            doc.entry_keys,
        )
    ):
        raise InvalidMutation(
            "Historical account statement bytes differ from their protected proof"
        )
    attempts = {a.number: a for a in call.attempts}
    entries = []
    for entry in statement.entries:
        attempt = attempts.get(entry.attempt)
        binding = next(
            (
                b
                for b in rows.bindings
                if (b.call_id, b.attempt_number) == (call.call_id, entry.attempt)
            ),
            None,
        )
        receipt = next((r for r in rows.receipts if r.id == entry.receipt_id), None)
        if attempt is None or binding is None or receipt is None or attempt.sent_at is None:
            raise InvalidMutation("Historical billing entry has no exact original sent attempt")
        send = ModelSendSnapshot.model_validate(binding.snapshot)
        normalized = ModelCallReceipt.model_validate_json(json.dumps(receipt.body), strict=True)
        observed = next((o for o in attempt.observations if o.receipt_id == receipt.id), None)
        if (
            entry.target != send.target
            or entry.send_checksum != attempt.send_checksum
            or entry.send_checksum != payload_checksum(send.model_dump(mode="json"))
            or (receipt.call_id, receipt.attempt_number, receipt.checksum)
            != (call.call_id, entry.attempt, entry.receipt_checksum)
            or payload_checksum(receipt.body) != receipt.checksum
            or entry.provider_request_id_checksum
            != request_id_checksum(normalized.provider_request_id)
            or normalized.outcome == "unknown"
            or normalized.received_at is None
            or normalized.requested_target != send.target.target_key
            or observed is None
            or observed.receipt_checksum != receipt.checksum
            or not send.sent_at <= entry.charged_at <= statement.confirmed_at
        ):
            raise InvalidMutation(
                "Historical billing entry differs from actual response bytes and send"
            )
        entries.append(
            HistoricalBillingEntry.model_validate(
                {k: v for k, v in entry.model_dump().items() if k != "target"}
            )
        )
    return HistoricalModelCharge.model_validate(
        {
            "settlement_id": settlement.id,
            "evidence_id": evidence.id,
            "evidence_checksum": evidence.checksum,
            "statement": pin,
            "kind": doc.kind,
            "confirmed_at": doc.confirmed_at,
            "amount_cny": doc.amount_cny,
            "entries": tuple(entries),
        }
    )
