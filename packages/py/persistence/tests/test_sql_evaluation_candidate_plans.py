"""Pinned template inspection with read-only session doubles, not native database proof."""

import hashlib
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.execution import ExecutionFactStore, QualifiedReleaseRecord
from gridcrew_application.position_blueprints import (
    platform_position_templates,
    template_blueprint,
    template_profile_document,
)
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateView,
    ReleaseDependencyManifest,
    assembly_bytes,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_candidate_plans import SqlCandidateEvaluationInspector
from gridcrew_persistence.models import PositionTemplateVersion
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_assembly_snapshot import snapshot


class Session:
    def __init__(self, row: PositionTemplateVersion) -> None:
        self.row = row
        self.queries: list[object] = []

    async def __aenter__(self) -> "Session":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    def __call__(self) -> "Session":
        return self

    async def scalar(self, query: object) -> PositionTemplateVersion:
        self.queries.append(query)
        return self.row


def fixture() -> tuple[Session, SqlCandidateEvaluationInspector, AssemblyCandidateView]:
    body = snapshot()
    source = platform_position_templates()[0]
    blueprint = template_blueprint(source)
    checksum = payload_checksum(
        template_profile_document(source.name, source.responsibilities, blueprint)
    )
    ref = {
        "kind": "position_template",
        "object_id": str(UUID(int=70)),
        "version": 1,
        "schema_version": 2,
        "scope": {"tenant_id": str(UUID(int=1))},
        "checksum": checksum,
    }
    dep = {"reference": ref}
    body["dependency_manifest"]["nodes"][0]["dependencies"] = [dep]
    body["dependency_manifest"]["nodes"].append({"descriptor": dep, "dependencies": []})
    body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
        body["dependency_manifest"]
    ).model_dump(mode="json")
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    parsed = AssembledReleaseSnapshot.model_validate(body)
    candidate = AssemblyCandidateView(
        release_id=UUID(int=100),
        snapshot=parsed,
        checksum=hashlib.sha256(assembly_bytes(parsed.model_dump(mode="json"))).hexdigest(),
        evaluation_context_id=UUID(int=101),
        evaluation_principal_id=UUID(int=102),
        evaluation_workspace_id=UUID(int=103),
    )
    session = Session(
        PositionTemplateVersion(
            tenant_id=UUID(int=1),
            template_id=UUID(int=70),
            version=1,
            name=source.name,
            schema_version=2,
            checksum=checksum,
            responsibilities={
                "items": list(source.responsibilities),
                "assembly": blueprint.model_dump(mode="json"),
            },
        )
    )

    async def qualification(
        tenant: UUID, identity: UUID, *, workspace_id: UUID | None
    ) -> QualifiedReleaseRecord | None:
        assert tenant == UUID(int=1) and identity == candidate.release_id
        assert workspace_id == candidate.evaluation_workspace_id
        return None

    return (
        session,
        SqlCandidateEvaluationInspector(
            cast(async_sessionmaker[AsyncSession], session),
            cast(ExecutionFactStore, SimpleNamespace(get_release_qualification=qualification)),
        ),
        candidate,
    )


async def test_inspector_uses_candidates_pinned_template_and_actual_isolation_scope() -> None:
    session, inspector, candidate = fixture()
    value = await inspector.inspect(UUID(int=1), candidate)
    assert value.blueprint and value.blueprint.platform_source.key == "source_cite"
    assert value.qualified is None
    assert "position_template_versions.version" in str(session.queries[0])
    assert "current_version" not in str(session.queries[0])


async def test_changed_template_checksum_is_rejected_without_a_current_version_fallback() -> None:
    session, inspector, candidate = fixture()
    session.row.checksum = "f" * 64
    with pytest.raises(InvalidMutation):
        await inspector.inspect(UUID(int=1), candidate)


async def test_cross_tenant_inspection_is_rejected_before_sql() -> None:
    session, inspector, candidate = fixture()
    with pytest.raises(InvalidMutation):
        await inspector.inspect(UUID(int=999), candidate)
    assert not session.queries
