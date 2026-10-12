"""Explicit release purposes and facts; executable status never grants formal qualification."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from gridcrew_domain.assembly import AssetScope, require_checksum, require_uuid


class ReleasePurpose(StrEnum):
    ACCEPTANCE = "acceptance"
    EVALUATION = "evaluation"
    FORMAL = "formal"


class ReleaseUseDenied(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ReleaseQualificationFacts:
    scope: AssetScope
    release_id: UUID
    employee_id: UUID
    checksum: str
    source_kind: str
    status: str
    published: bool
    evaluation_context_id: UUID | None
    evaluation_principal_id: UUID | None
    evaluation_workspace_id: UUID | None
    activated_workspace_id: UUID | None

    def __post_init__(self) -> None:
        require_uuid(self.release_id, "release_id")
        require_uuid(self.employee_id, "employee_id")
        require_checksum(self.checksum)
        for name in (
            "evaluation_context_id",
            "evaluation_principal_id",
            "evaluation_workspace_id",
            "activated_workspace_id",
        ):
            value = getattr(self, name)
            if value is not None:
                require_uuid(value, name)
        if type(self.published) is not bool:
            raise ValueError("publication must be a trusted boolean fact")


def require_release_use(
    facts: ReleaseQualificationFacts,
    *,
    purpose: ReleasePurpose,
    scope: AssetScope,
    employee_id: UUID,
    actor_principal_id: UUID,
    environment: str,
    evaluation_context_id: UUID | None,
) -> None:
    if not isinstance(purpose, ReleasePurpose):
        raise ReleaseUseDenied("an explicit release purpose is required")
    require_uuid(employee_id, "employee_id")
    require_uuid(actor_principal_id, "actor_principal_id")
    if evaluation_context_id is not None:
        require_uuid(evaluation_context_id, "evaluation_context_id")
    if (
        facts.scope.tenant_id != scope.tenant_id
        or facts.employee_id != employee_id
        or facts.status != "executable"
    ):
        raise ReleaseUseDenied("release identity or status is not usable")
    if (
        facts.scope.organization_id is not None
        and facts.scope.organization_id != scope.organization_id
    ):
        raise ReleaseUseDenied("release belongs to another organization")
    if facts.scope.workspace_id is not None and facts.scope.workspace_id != scope.workspace_id:
        raise ReleaseUseDenied("release belongs to another workspace")
    if purpose is ReleasePurpose.ACCEPTANCE:
        if (
            facts.source_kind != "acceptance_import"
            or environment not in {"development", "test"}
            or evaluation_context_id is not None
        ):
            raise ReleaseUseDenied("acceptance release requires its controlled environment")
        return
    if facts.source_kind != "assembly":
        raise ReleaseUseDenied("assembled release required")
    if purpose is ReleasePurpose.EVALUATION:
        if (
            evaluation_context_id is None
            or evaluation_context_id != facts.evaluation_context_id
            or actor_principal_id != facts.evaluation_principal_id
            or scope.workspace_id is None
            or scope.workspace_id != facts.evaluation_workspace_id
        ):
            raise ReleaseUseDenied("candidate requires its exact isolated context and principal")
        return
    if (
        evaluation_context_id is not None
        or not facts.published
        or scope.workspace_id is None
        or scope.workspace_id != facts.activated_workspace_id
    ):
        raise ReleaseUseDenied("formal release requires publication and workspace activation")
