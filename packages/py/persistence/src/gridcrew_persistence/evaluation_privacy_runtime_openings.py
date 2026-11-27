"""Reserved pre-dispatch provenance in existing Evidence, with normal IAM/audit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.evaluation_privacy_runtime_openings import (
    OPENING_KIND,
    OPENING_SOURCE,
    runtime_opening_evidence_id,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select

from gridcrew_persistence.artifacts import _evidence_payload, _evidence_record
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_actions


class SqlRuntimeOpeningIndex:
    def __init__(self, sessions: Any) -> None:
        self._sessions = sessions

    async def select(self, plan: EvaluationPrivacyPlan) -> Any:
        s = plan.scope
        async with self._sessions() as session:
            rows = (
                await session.scalars(
                    select(Evidence)
                    .where(
                        Evidence.tenant_id == s.tenant_id,
                        Evidence.organization_id == s.organization_id,
                        Evidence.workspace_id == s.workspace_id,
                        Evidence.source_kind == OPENING_KIND,
                        Evidence.source == OPENING_SOURCE,
                        Evidence.request_id == str(plan.window_id),
                    )
                    .limit(2)
                )
            ).all()
            if len(rows) > 1:
                raise InvalidMutation("Competing original native pre-dispatch sources")
            return _evidence_record(rows[0]) if rows else None

    async def record(
        self, subject: AuthorizationSubject, authorization: AuthorizationService, registration: Any
    ) -> Any:
        from gridcrew_application.evaluation_privacy_runtime_openings import (
            validate_opening_registration,
        )

        plan, details = validate_opening_registration(registration)
        s = plan.scope
        if subject.tenant_id != s.tenant_id:
            raise InvalidMutation("Opening collector belongs to another tenant")
        if plan.window_id is None:
            raise InvalidMutation("Native opening requires a registered window")
        identity = runtime_opening_evidence_id(s.tenant_id, plan.window_id)
        digest = payload_checksum(details)
        targets = (
            (
                AuthorizationRequest(
                    Action.EVIDENCE_CREATE.value,
                    "evidence",
                    None,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(),
            ),
        )
        context = await require_current_actions(authorization, subject, targets)
        metadata = MutationMetadata(
            Action.EVIDENCE_CREATE.value,
            f"privacy-native-opening:{identity}",
            digest,
            context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            old = await session.scalar(
                select(Evidence).where(Evidence.tenant_id == s.tenant_id, Evidence.id == identity)
            )
            if old is not None:
                if (
                    old.source_kind,
                    old.source,
                    old.checksum,
                    old.verification_details,
                    old.organization_id,
                    old.workspace_id,
                ) != (
                    OPENING_KIND,
                    OPENING_SOURCE,
                    digest,
                    details,
                    s.organization_id,
                    s.workspace_id,
                ):
                    raise IdempotencyConflict(
                        "Original opening cannot acquire different provenance"
                    )
                if await require_current_actions(authorization, subject, targets) != context:
                    raise InvalidMutation("Opening collector IAM changed")
                return _evidence_record(old)
            now = datetime.now(UTC)
            row = Evidence(
                id=identity,
                tenant_id=s.tenant_id,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
                source_kind=OPENING_KIND,
                source=OPENING_SOURCE,
                request_id=str(plan.window_id),
                service_or_model_version="gridcrew.evaluation.native-opening.v1",
                data_time=now,
                checksum=digest,
                verification_status="verified",
                verification_details=details,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
                created_at=now,
            )
            if await require_current_actions(authorization, subject, targets) != context:
                raise InvalidMutation("Opening collector IAM changed")
            session.add(row)
            await session.flush()
            result = _evidence_record(row)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="evidence",
                object_id=identity,
                object_version=1,
                result=_evidence_payload(result),
                before=None,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
            )
            return result
