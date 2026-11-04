"""Metadata-only opening port for pinned observer orchestration tests.

It supplies no native producer, full source window, archive content or privacy
completion evidence. Results must remain unknown; live admission uses real M1
and the owned host instead of this explicit software I/O port.
"""

from gridcrew_application import AuthorizationSubject
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    PrivacySourceReference,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot

from tests.test_m3_privacy_openings import SqlOpeningPort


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
