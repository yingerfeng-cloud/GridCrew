"""Reusable immutable candidate history for software tests, not execution evidence."""

import hashlib
from datetime import UTC, datetime
from uuid import UUID

from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    assembly_bytes,
)

from tests.fixtures.m3_assembly_snapshot import snapshot


def history(version: int = 2) -> AssemblyCandidateHistoryView:
    body = snapshot()
    body["release_version"] = version
    parsed = AssembledReleaseSnapshot.model_validate(body)
    return AssemblyCandidateHistoryView(
        receipt=AssemblyCandidateView(
            release_id=UUID(int=100 + version),
            snapshot=parsed,
            checksum=hashlib.sha256(assembly_bytes(parsed.model_dump(mode="json"))).hexdigest(),
            evaluation_context_id=UUID(int=201),
            evaluation_principal_id=UUID(int=202),
            evaluation_workspace_id=UUID(int=203),
        ),
        status="executable",
        assembled_at=datetime.now(UTC),
        assembled_by=UUID(int=6),
        revoked_at=None,
        publication_id=None,
        published_at=None,
        evaluation_gate_id=None,
        evaluation_gate_decision=None,
    )
