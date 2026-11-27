"""Metadata-only opening port for pinned observer orchestration tests.

It supplies no native producer, full source window, archive content or privacy
completion evidence. Results must remain unknown; live admission uses real M1
and the owned host instead of this explicit software I/O port.
"""

from datetime import timedelta
from uuid import uuid4

from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    PrivacySourceReference,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_privacy_openings import SqlOpeningPort


def with_registered_opening(record: EvaluationRunReadRecord) -> EvaluationRunReadRecord:
    """Metadata port for a v2 opening recorded before the fixture's registration."""
    s, r = record.snapshot, record.receipt
    plan = compile_run_privacy_plan(s)
    basis = dict(
        scope=s.scope,
        captured_by=r.created_by,
        captured_at=r.created_at - timedelta(seconds=1),
        size_bytes=100,
    )

    def reference() -> dict[str, object]:
        return dict(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64)

    def origin(kind: str) -> dict[str, object]:
        return dict(
            **basis, kind=kind, artifact=reference(), evidence_id=uuid4(), source_checksum="a" * 64
        )

    opening = EvaluationPrivacyOpening.model_validate(
        dict(
            **basis,
            profile="gridcrew.evaluation.privacy-opening.v2",
            run_id=s.run_id,
            artifact=reference(),
            upload_evidence_id=uuid4(),
            window_id=plan.window_id,
            plan_checksum=plan.checksum,
            process_roster=origin("process_roster"),
            route_inventory=origin("route_inventory"),
        )
    )
    snapshot = s.model_copy(update={"privacy_opening": opening})
    return EvaluationRunReadRecord(
        snapshot,
        r.model_copy(update={"checksum": payload_checksum(snapshot.model_dump(mode="json"))}),
    )


class ObserverOpeningMetadataPort(SqlOpeningPort):
    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        plan: EvaluationPrivacyPlan,
    ) -> EvaluationPrivacyOpening:
        opening = await super().capture(subject, snapshot, plan)
        if plan.window_id is None:
            return opening

        def source(kind: str) -> PrivacySourceReference:
            return PrivacySourceReference.model_validate(
                {
                    "kind": kind,
                    "scope": opening.scope,
                    "artifact": opening.artifact,
                    "evidence_id": opening.upload_evidence_id,
                    "source_checksum": opening.plan_checksum,
                    "captured_by": opening.captured_by,
                    "captured_at": opening.captured_at,
                    "size_bytes": opening.size_bytes,
                }
            )

        self.original = EvaluationPrivacyOpening.model_validate(
            {
                **opening.model_dump(),
                "profile": "gridcrew.evaluation.privacy-opening.v2",
                "window_id": plan.window_id,
                "process_roster": source("process_roster"),
                "route_inventory": source("route_inventory"),
            }
        )
        return self.original
