"""Verify confirmed account statements against original sends before releasing held funds.

This reader does not import bills, infer a charge from usage, grant execution, or send HTTP.
The private billing producer is a separate trust boundary, still required for real invoices.
"""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal

from gridcrew_application import (
    ArtifactService,
    AuthorizationRequest,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_charges import (
    CHARGE_KIND,
    CHARGE_SOURCE,
    ModelChargeDocument,
    ModelChargeStatement,
)
from gridcrew_contracts.model_test_costs import ModelTestCostDocument
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import money
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetSettlement
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_closed_task import closed_model_task
from gridcrew_persistence.model_observations import (
    SqlModelTransportObservations,
    bound_send,
    request_id_checksum,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
)
from gridcrew_persistence.selected_permissions import require_current_actions

VERSION = "gridcrew-model-account-charge-v1"


def charge_document(evidence: Evidence) -> ModelChargeDocument:
    try:
        doc = ModelChargeDocument.model_validate_json(
            json.dumps(evidence.verification_details), strict=True
        )
    except ValueError:
        raise InvalidMutation("Confirmed account charge Evidence is invalid") from None
    if (
        evidence.source_kind != CHARGE_KIND
        or evidence.source != CHARGE_SOURCE
        or evidence.schema_version != 1
        or evidence.verification_status != "verified"
        or evidence.service_or_model_version != VERSION
        or evidence.id != doc.evidence_id()
        or evidence.request_id != str(evidence.id)
        or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
        or (
            evidence.tenant_id,
            evidence.organization_id,
            evidence.workspace_id,
            evidence.actor_id,
            evidence.data_time,
            evidence.created_at,
        )
        != (
            doc.scope.tenant_id,
            doc.scope.organization_id,
            doc.scope.workspace_id,
            doc.collector_principal_id,
            doc.confirmed_at,
            doc.confirmed_at,
        )
        or doc.confirmed_at > datetime.now(UTC)
    ):
        raise InvalidMutation("Account charge is not its exact protected server Evidence")
    return doc


class SqlModelChargeVerification:
    def __init__(
        self, observations: SqlModelTransportObservations, artifacts: ArtifactService
    ) -> None:
        self._observations, self._artifacts = observations, artifacts

    async def verified_charge(
        self,
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        amount: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        amount = money(amount)
        doc = charge_document(evidence)
        if (
            (
                doc.scope.tenant_id,
                doc.reservation_id,
                doc.operation_id,
                doc.request_hash,
                doc.kind,
                doc.amount_cny,
                doc.collector_principal_id,
            )
            != (
                reservation.tenant_id,
                reservation.id,
                reservation.operation_id,
                reservation.request_hash,
                "additional" if additional else "primary",
                amount,
                self._observations._collector.principal_id,
            )
            or reservation.sent_at is None
            or reservation.state not in {"held", "pending", "settled"}
            or self._observations._collector.tenant_id != reservation.tenant_id
        ):
            raise InvalidMutation("Charge differs from its sent reservation, collector or kind")
        call = await session.scalar(
            select(ModelCall)
            .where(
                ModelCall.tenant_id == reservation.tenant_id,
                ModelCall.id == doc.call_id,
                ModelCall.operation_id == reservation.operation_id,
            )
            .with_for_update()
        )
        if call is None:
            raise InvalidMutation("Charge has no exact original model call")
        request = _request(call)
        c = request.context
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == reservation.tenant_id,
                ActivityOperation.operation_id == reservation.operation_id,
            )
        )
        if (
            operation is None
            or (
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
            )
            != (
                c.owner_id,
                "model_call",
                "employee_release",
                c.release.object_id,
                request.request_hash,
            )
            or (
                doc.scope != c.scope
                or doc.task_id != c.owner_id
                or request.budget_reservation_id != reservation.id
                or request.request_hash != reservation.request_hash
            )
        ):
            raise InvalidMutation("Charge original Task, scope, Release or request differs")
        # Releasing the logical call's entire reservation is unsafe while the
        # original Task may start another native attempt. Keep holds until its
        # current final Run is closed, including cancellation and failed Tasks.
        await closed_model_task(session, reservation.tenant_id, c.owner_id)
        statement = await self._statement(session, evidence, doc)
        attempts = tuple(
            await session.scalars(
                select(ModelCallAttempt).where(
                    ModelCallAttempt.tenant_id == reservation.tenant_id,
                    ModelCallAttempt.call_id == call.id,
                )
            )
        )
        sent = {a.number for a in attempts if a.sent_at is not None}
        covered = {e.attempt for e in statement.entries}
        if not sent or (not additional and covered != sent) or not covered <= sent:
            raise InvalidMutation("Primary charge must cover every actual sent attempt")
        grant = None
        for entry in statement.entries:
            _, send = await bound_send(session, request, call.id, entry.attempt)
            receipt = await session.scalar(
                select(ModelCallStoredReceipt).where(
                    ModelCallStoredReceipt.tenant_id == reservation.tenant_id,
                    ModelCallStoredReceipt.id == entry.receipt_id,
                    ModelCallStoredReceipt.call_id == call.id,
                    ModelCallStoredReceipt.attempt_number == entry.attempt,
                )
            )
            if (
                receipt is None
                or receipt.checksum != entry.receipt_checksum
                or (payload_checksum(receipt.body) != receipt.checksum)
            ):
                raise InvalidMutation("Account charge has no exact original persisted receipt")
            try:
                normalized = ModelCallReceipt.model_validate_json(
                    json.dumps(receipt.body), strict=True
                )
            except ValueError:
                raise InvalidMutation("Account charge original receipt is invalid") from None
            observed = await self._observations.read_observation(session, request, normalized)
            if (
                entry.target != send.target
                or entry.send_checksum != payload_checksum(send.model_dump(mode="json"))
                or entry.provider_request_id_checksum
                != request_id_checksum(normalized.provider_request_id)
                or normalized.received_at is None
                or normalized.outcome == "unknown"
                or not send.sent_at <= entry.charged_at <= statement.confirmed_at
                or normalized.requested_target != send.target.target_key
                or observed.context.send != send
            ):
                raise InvalidMutation(
                    "Account line differs from its actual target, send or response"
                )
            if grant is not None and (
                set(grant.account_ids) != set(observed.grant.account_ids)
                or grant.context != observed.grant.context
            ):
                raise InvalidMutation(
                    "Charge collection authority changed between original attempts"
                )
            grant = observed.grant
        assert grant is not None
        await self._previous(session, reservation, evidence, doc)
        scope = ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        await require_current_actions(
            self._observations._authorization,
            self._observations._collector,
            (
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_READ.value, "evidence", evidence.id, scope
                    ),
                    ResourceAttributes(status="active"),
                ),
                (
                    AuthorizationRequest(
                        Action.ARTIFACT_READ.value, "artifact", doc.statement.artifact_id, scope
                    ),
                    ResourceAttributes(status="active"),
                ),
                (
                    AuthorizationRequest(
                        Action.ARTIFACT_DOWNLOAD.value, "artifact", doc.statement.artifact_id, scope
                    ),
                    ResourceAttributes(status="active"),
                ),
            ),
        )
        return grant

    async def _statement(
        self,
        session: AsyncSession,
        evidence: Evidence,
        doc: ModelChargeDocument,
    ) -> ModelChargeStatement:
        source = doc.statement
        artifact = await session.scalar(
            select(Artifact).where(
                Artifact.tenant_id == evidence.tenant_id,
                Artifact.id == source.artifact_id,
            )
        )
        version = await session.scalar(
            select(ArtifactVersion).where(
                ArtifactVersion.tenant_id == evidence.tenant_id,
                ArtifactVersion.artifact_id == source.artifact_id,
                ArtifactVersion.version == source.artifact_version,
            )
        )
        link = await session.scalar(
            select(ArtifactEvidenceLink).where(
                ArtifactEvidenceLink.tenant_id == evidence.tenant_id,
                ArtifactEvidenceLink.artifact_id == source.artifact_id,
                ArtifactEvidenceLink.artifact_version == source.artifact_version,
                ArtifactEvidenceLink.evidence_id == evidence.id,
                ArtifactEvidenceLink.relation_type == "supports",
                ArtifactEvidenceLink.status == "active",
            )
        )
        if (
            artifact is None
            or version is None
            or link is None
            or (
                artifact.workspace_id,
                artifact.status,
                artifact.created_by,
                version.created_by,
                version.checksum,
                version.size_bytes,
                version.media_type,
                version.storage_status,
                version.scan_status,
                link.created_by,
            )
            != (
                doc.scope.workspace_id,
                "active",
                doc.collector_principal_id,
                doc.collector_principal_id,
                source.checksum,
                doc.statement_bytes,
                "application/json",
                "available",
                "clean",
                doc.collector_principal_id,
            )
        ):
            raise InvalidMutation("Account statement Artifact, version or protected link differs")
        download = await self._artifacts.download_bounded(
            self._observations._collector,
            source.artifact_id,
            source.artifact_version,
            max_bytes=doc.statement_bytes,
        )
        try:
            statement = ModelChargeStatement.model_validate_json(download.content, strict=True)
        except ValueError:
            raise InvalidMutation("Confirmed account statement content is invalid") from None
        if (
            hashlib.sha256(download.content).hexdigest() != source.checksum
            or (download.size_bytes, download.checksum, download.media_type)
            != (doc.statement_bytes, source.checksum, "application/json")
            or assembly_bytes(statement.model_dump(mode="json")) != download.content
            or (
                statement.scope,
                statement.task_id,
                statement.call_id,
                statement.operation_id,
                statement.reservation_id,
                statement.request_hash,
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
                doc.confirmed_at,
                doc.amount_cny,
                doc.entry_keys,
            )
        ):
            raise InvalidMutation("Account statement bytes or exact charge graph differ")
        return statement

    @staticmethod
    async def _previous(
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        doc: ModelChargeDocument,
    ) -> None:
        prior = tuple(
            await session.scalars(
                select(ModelBudgetSettlement).where(
                    ModelBudgetSettlement.tenant_id == reservation.tenant_id,
                    ModelBudgetSettlement.reservation_id == reservation.id,
                )
            )
        )
        primary_seen = False
        for settlement in prior:
            if settlement.kind == "unsent_release":
                raise InvalidMutation("A released unsent reservation cannot have account charges")
            previous = await session.get(Evidence, settlement.evidence_id)
            if previous is None:
                raise InvalidMutation("Previous account settlement has no protected proof")
            if settlement.kind == "test_calculation":
                # A calculation has no invoice-entry keys and cannot satisfy primary billing.
                from gridcrew_persistence.model_test_costs import test_cost_document

                calculation: ModelTestCostDocument = test_cost_document(previous)
                if (
                    calculation.operation_id != doc.operation_id
                    or calculation.task_id != doc.task_id
                    or calculation.request_hash != doc.request_hash
                    or calculation.reservation_id != reservation.id
                    or calculation.scope != doc.scope
                    or calculation.call_id != doc.call_id
                    or calculation.calculated_amount_cny != settlement.amount
                    or previous.checksum != settlement.proof_hash
                ):
                    raise InvalidMutation(
                        "Previous test calculation differs from its original proof"
                    )
                continue
            original = charge_document(previous)
            if (
                original.operation_id != doc.operation_id
                or original.task_id != doc.task_id
                or original.request_hash != doc.request_hash
                or original.reservation_id != reservation.id
                or original.scope != doc.scope
                or original.call_id != doc.call_id
                or original.amount_cny != settlement.amount
                or original.kind != settlement.kind
                or previous.checksum != settlement.proof_hash
            ):
                raise InvalidMutation("Previous account settlement differs from its original proof")
            primary_seen |= settlement.kind == "primary"
            if previous.id == evidence.id:
                continue
            if set(original.entry_keys) & set(doc.entry_keys):
                raise InvalidMutation("An account billing entry cannot be charged twice")
            if original.kind == doc.kind == "primary":
                raise InvalidMutation("An original call has only one primary account charge")
        if doc.kind == "additional" and not primary_seen:
            raise InvalidMutation("Additional actual cost requires a prior primary charge")
