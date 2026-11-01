"""Archive the server-derived source plan before dispatch through ordinary M1 storage.

This fixes what must be collected. Missing process/route openings remain missing;
upload verification never becomes a complete-window or privacy qualification.
"""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    PrivacySourceReference,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_contracts.json_values import decode_json
from pydantic import AwareDatetime, Field

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan

MAX_OPENING_BYTES = 262144


class PrivacyOpeningDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.privacy-opening-document.v1"] = (
        "gridcrew.evaluation.privacy-opening-document.v1"
    )
    plan: EvaluationPrivacyPlan
    captured_by: UUID
    captured_at: AwareDatetime
    process_roster: PrivacySourceReference | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    route_inventory: PrivacySourceReference | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class EvaluationRunPrivacyOpenings(Protocol):
    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
    ) -> EvaluationPrivacyOpening: ...

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
        opening: EvaluationPrivacyOpening,
    ) -> None: ...

    async def verify_archived(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        opening: EvaluationPrivacyOpening,
    ) -> None: ...


class EvaluationPrivacyRuntimeOpenings(Protocol):
    """Owned producer capture before dispatch, selected by the server, never a POST DTO."""

    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
    ) -> tuple[PrivacySourceReference, PrivacySourceReference]: ...

    async def verify(
        self,
        subject: AuthorizationSubject,
        plan: EvaluationPrivacyPlan,
        roster: PrivacySourceReference,
        routes: PrivacySourceReference,
    ) -> None: ...


class EvaluationPrivacyOpeningService:
    def __init__(
        self, artifacts: ArtifactService, *, runtime: EvaluationPrivacyRuntimeOpenings | None = None
    ) -> None:
        self._artifacts = artifacts
        self._runtime = runtime

    @staticmethod
    def _plan(snapshot: EvaluationRunSnapshot, plan: EvaluationPrivacyPlan) -> None:
        if plan != compile_run_privacy_plan(snapshot):
            raise InvalidMutation("Privacy opening differs from its server-derived source plan")

    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
    ) -> EvaluationPrivacyOpening:
        self._plan(snapshot, plan)
        if subject.tenant_id != plan.scope.tenant_id or snapshot.privacy_opening is not None:
            raise InvalidMutation("Privacy opening requires a new exact scoped run")
        roster: PrivacySourceReference | None = None
        routes: PrivacySourceReference | None = None
        if plan.profile.endswith(".v2"):
            if self._runtime is None:
                raise InvalidMutation(
                    "Whole privacy Run requires its actual pre-dispatch owned producer"
                )
            roster, routes = await self._runtime.capture(subject, snapshot, plan)
            await self._runtime.verify(subject, plan, roster, routes)
        document = PrivacyOpeningDocument(
            plan=plan,
            captured_by=subject.principal_id,
            captured_at=datetime.now(UTC),
            process_roster=roster,
            route_inventory=routes,
        )
        content = assembly_bytes(document.model_dump(mode="json"))
        if len(content) > MAX_OPENING_BYTES:
            raise InvalidMutation("Privacy opening plan exceeds its complete byte bound")
        checksum = hashlib.sha256(content).hexdigest()
        assert snapshot.scope.workspace_id is not None
        artifact = await self._artifacts.create_artifact(
            subject,
            workspace_id=snapshot.scope.workspace_id,
            business_key="eval-privacy-opening-" + snapshot.run_id.hex,
            title="M3 evaluation required privacy sources",
            idempotency_key=f"eval-privacy-opening:{snapshot.run_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield content

        uploaded = await self._artifacts.upload_version(
            subject,
            artifact.id,
            filename="evaluation-privacy-opening.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=checksum,
            idempotency_key=f"eval-privacy-opening:{snapshot.run_id}:{checksum}",
        )
        if (
            uploaded.state != "committed"
            or uploaded.actor_id != subject.principal_id
            or uploaded.artifact_version.artifact_id != artifact.id
            or uploaded.artifact_version.checksum != checksum
            or uploaded.artifact_version.size_bytes != len(content)
            or uploaded.evidence.actor_id != subject.principal_id
            or uploaded.evidence.checksum != checksum
            or uploaded.evidence.verification_status != "verified"
        ):
            raise InvalidMutation("Privacy opening requires its committed M1 upload")
        opening = EvaluationPrivacyOpening(
            profile="gridcrew.evaluation.privacy-opening.v2"
            if plan.profile.endswith(".v2")
            else "gridcrew.evaluation.privacy-opening.v1",
            window_id=plan.window_id,
            process_roster=roster,
            route_inventory=routes,
            run_id=plan.run_id,
            scope=plan.scope,
            plan_checksum=plan.checksum,
            captured_by=subject.principal_id,
            captured_at=document.captured_at,
            artifact=PayloadReference(
                artifact_id=artifact.id,
                artifact_version=uploaded.artifact_version.version,
                checksum=checksum,
            ),
            upload_evidence_id=uploaded.evidence.id,
            size_bytes=len(content),
        )
        await self.verify(subject, snapshot, plan, opening)
        return opening

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
        opening: EvaluationPrivacyOpening,
    ) -> None:
        self._plan(snapshot, plan)
        document = await self._read_original(subject, snapshot, opening)
        if document.plan != plan:
            raise InvalidMutation("Privacy opening archive differs from its original plan")

    async def verify_archived(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        opening: EvaluationPrivacyOpening,
    ) -> None:
        await self._read_original(subject, snapshot, opening)

    async def _read_original(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        opening: EvaluationPrivacyOpening,
    ) -> PrivacyOpeningDocument:
        if (opening.run_id, opening.scope) != (snapshot.run_id, snapshot.scope) or (
            subject.tenant_id != snapshot.scope.tenant_id
        ):
            raise InvalidMutation("Privacy opening belongs to another immutable run")
        # Recheck immutable business semantics under the current reader. The
        # archived compiler pin identifies the original code; a software upgrade
        # must not replace that pin or require it to equal today's implementation.
        plan = compile_run_privacy_plan(snapshot)
        artifact = await self._artifacts.get_artifact(subject, opening.artifact.artifact_id)
        evidence = await self._artifacts.get_evidence(subject, opening.upload_evidence_id)
        if (
            (artifact.tenant_id, artifact.organization_id, artifact.workspace_id, artifact.status)
            != (plan.scope.tenant_id, plan.scope.organization_id, plan.scope.workspace_id, "active")
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.actor_id,
            )
            != (
                plan.scope.tenant_id,
                plan.scope.organization_id,
                plan.scope.workspace_id,
                opening.captured_by,
            )
            or evidence.source_kind != "user_upload"
            or evidence.verification_status != "verified"
            or evidence.checksum != opening.artifact.checksum
        ):
            raise InvalidMutation("Privacy opening M1 range or upload Evidence changed")
        stored = await self._artifacts.download_bounded(
            subject,
            artifact.id,
            opening.artifact.artifact_version,
            max_bytes=MAX_OPENING_BYTES,
        )
        if (
            stored.media_type != "application/json"
            or stored.size_bytes != opening.size_bytes
            or stored.checksum != opening.artifact.checksum
            or hashlib.sha256(stored.content).hexdigest() != opening.artifact.checksum
        ):
            raise InvalidMutation("Privacy opening bytes differ from their immutable reference")
        document = PrivacyOpeningDocument.model_validate(
            decode_json(stored.content, max_bytes=MAX_OPENING_BYTES, max_depth=32)
        )
        if (document.plan.checksum, document.captured_by, document.captured_at) != (
            opening.plan_checksum,
            opening.captured_by,
            opening.captured_at,
        ) or document.plan.model_dump(exclude={"checksum", "compiler_checksum"}) != plan.model_dump(
            exclude={"checksum", "compiler_checksum"}
        ):
            raise InvalidMutation("Privacy opening archive differs from its original plan")
        if (document.process_roster, document.route_inventory) != (
            opening.process_roster,
            opening.route_inventory,
        ):
            raise InvalidMutation(
                "Privacy runtime origins require their actual producer "
                "frozen in original opening bytes"
            )
        if document.plan.profile.endswith(".v2"):
            if (
                opening.profile != "gridcrew.evaluation.privacy-opening.v2"
                or opening.window_id != document.plan.window_id
                or self._runtime is None
                or opening.process_roster is None
                or opening.route_inventory is None
            ):
                raise InvalidMutation(
                    "Whole privacy opening requires its original current authorized producer reader"
                )
            await self._runtime.verify(
                subject, document.plan, opening.process_roster, opening.route_inventory
            )
        elif opening.process_roster is not None or opening.route_inventory is not None:
            raise InvalidMutation(
                "Historical privacy openings cannot acquire later runtime origins"
            )
        current_artifact = await self._artifacts.get_artifact(subject, artifact.id)
        current_evidence = await self._artifacts.get_evidence(subject, evidence.id)
        if current_artifact != artifact or current_evidence != evidence:
            raise InvalidMutation("Privacy opening sources changed during read")
        return document
