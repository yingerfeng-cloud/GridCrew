"""The observation adapter requires the existing authoritative SQL port, never caller locations.

The original resolver's complete graph/query guards have their independent native suite;
this module isolates version selection and exact propagation, without PostgreSQL I/O.
"""

from typing import Any, Literal, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import ApprovedModelPayload, approved_model_payloads
from gridcrew_application.source_observations import required_source_observations
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_request_inputs import required_evaluation_observations
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    Position,
    Task,
    TaskInputArtifact,
    Workspace,
)
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def evaluation_request() -> tuple[Any, ApprovedModelPayload]:
    f, approved = bound_fixture(version=15)
    request = f.m.request.model_copy(
        update={"context": f.m.request.context.model_copy(update={"purpose": "evaluation"})}
    )
    f.m.request = ModelCallRequest.model_validate(
        {
            **request.model_dump(),
            "request_hash": model_request_hash(request),
        }
    )
    return f, approved


def ordinary(purpose: Literal["formal", "sandbox"]) -> tuple[Any, Any]:
    """Typed persisted rows at an explicit session port; no actual SQL/IAM is asserted."""
    f, _ = bound_fixture(version=15)
    old = next(p for p in approved_model_payloads() if p.kind == "case_input")
    f.m.references = (
        f.m.references[0].model_copy(update={"checksum": old.checksum}),
        *f.m.references[1:],
    )
    f.m.sources = (
        ArtifactDownload(
            "ordinary-goal", old.media_type, old.checksum, len(old.content), old.content
        ),
        *f.m.sources[1:],
    )
    f.rebind()
    c = f.m.request.context
    context_id = uuid4() if purpose == "sandbox" else None
    position_id = uuid4()
    manifest = TaskAgentInputManifest(
        purpose=purpose,
        employee_id=f.m.release.employee_id,
        execution_principal_id=c.actor_principal_id,
        evaluation_context_id=context_id,
        goal_input=f.m.references[0],
        sources=f.m.references[1:],
    )
    digest = payload_checksum(manifest.model_dump(mode="json"))
    owner = uuid4()
    assert owner != c.actor_principal_id
    context = c.model_copy(update={"purpose": purpose, "input_digest": digest})
    request = f.m.request.model_copy(update={"context": context})
    f.m.request = ModelCallRequest.model_validate(
        {**request.model_dump(), "request_hash": model_request_hash(request)}
    )
    rows = {
        Task: Task(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            employee_release_id=c.release.object_id,
            owner_principal_id=owner,
            input_manifest=manifest.model_dump(mode="json"),
            input_digest=digest,
        ),
        Artifact: Artifact(
            id=manifest.goal_input.artifact_id,
            tenant_id=c.scope.tenant_id,
            workspace_id=c.scope.workspace_id,
            status="active",
        ),
        DigitalEmployee: DigitalEmployee(
            id=manifest.employee_id,
            tenant_id=c.scope.tenant_id,
            position_id=position_id,
            owner_principal_id=owner,
            principal_id=c.actor_principal_id if purpose == "formal" else uuid4(),
            status="active",
        ),
        Position: Position(
            id=position_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            status="active",
        ),
        Workspace: Workspace(
            id=c.scope.workspace_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            status="active",
        ),
        ArtifactVersion: ArtifactVersion(
            tenant_id=c.scope.tenant_id,
            artifact_id=manifest.goal_input.artifact_id,
            version=manifest.goal_input.artifact_version,
            checksum=old.checksum,
            media_type=old.media_type,
            size_bytes=len(old.content),
            storage_status="available",
            scan_status="not_scanned",
        ),
        TaskInputArtifact: TaskInputArtifact(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            artifact_id=manifest.goal_input.artifact_id,
            artifact_version=manifest.goal_input.artifact_version,
            input_role="primary",
        ),
        EmployeeEvaluationContext: EmployeeEvaluationContext(
            id=context_id,
            tenant_id=c.scope.tenant_id,
            employee_id=manifest.employee_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            principal_id=c.actor_principal_id,
        ),
        EmployeeReleaseEvaluationBinding: EmployeeReleaseEvaluationBinding(
            tenant_id=c.scope.tenant_id,
            release_id=c.release.object_id,
            employee_id=manifest.employee_id,
            context_id=context_id,
        ),
    }

    class Session:
        async def get(self, cls: Any, _key: Any, **_kwargs: Any) -> Any:
            return rows[cls]

        async def scalar(self, query: Any) -> Any:
            assert query.column_descriptions[0]["entity"] is TaskInputArtifact
            return rows[TaskInputArtifact]

    return f, (Session(), rows)


@pytest.mark.parametrize("purpose", ["formal", "sandbox"])
async def test_ordinary_task_remains_usable_without_inventing_requested_locations(
    monkeypatch: pytest.MonkeyPatch,
    purpose: Literal["formal", "sandbox"],
) -> None:
    f, (session, _rows) = ordinary(purpose)

    async def no_case(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", no_case
    )
    result = await required_evaluation_observations(
        cast(AsyncSession, session), f.m.request, f.m.release
    )
    assert result is not None and result.items == ()
    # No Dataset rawV2 profile is fabricated. Available legacy locator samples stay optional.
    raw = f.m.composer.compose(
        f.m.request,
        f.m.release,
        f.m.prompt,
        f.m.sources,
        context_profile="gridcrew.model.acceptance-context.v4",
    )
    import json

    user = json.loads(json.loads(raw)[1]["content"])
    assert user["sources"] and all("facts" not in row for row in user["sources"])


@pytest.mark.parametrize(
    "fault",
    [
        "purpose",
        "scope",
        "source",
        "release",
        "goal",
        "version",
        "primary",
        "disabled",
        "context",
        "owner",
        "actor",
        "position_scope",
        "position_tenant",
    ],
)
async def test_ordinary_fallback_still_requires_actual_task_goal_version_and_scope(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f, (session, rows) = ordinary("sandbox" if fault == "context" else "formal")
    if fault == "purpose":
        rows[Task].input_manifest = {
            **rows[Task].input_manifest,
            "purpose": "evaluation",
            "evaluation_context_id": str(uuid4()),
        }
    elif fault == "scope":
        rows[Task].tenant_id = uuid4()
    elif fault == "source":
        rows[Task].input_manifest = {**rows[Task].input_manifest, "sources": []}
    elif fault == "release":
        rows[Task].employee_release_id = uuid4()
    elif fault == "goal":
        rows[Artifact].id = uuid4()
    elif fault == "version":
        rows[ArtifactVersion].checksum = "b" * 64
    elif fault == "primary":
        rows[TaskInputArtifact].artifact_id = uuid4()
    elif fault == "disabled":
        rows[Artifact].status = "disabled"
    elif fault == "owner":
        rows[DigitalEmployee].owner_principal_id = uuid4()
    elif fault == "actor":
        rows[DigitalEmployee].principal_id = uuid4()
    elif fault == "position_scope":
        rows[Position].organization_id = uuid4()
    elif fault == "position_tenant":
        rows[Position].tenant_id = uuid4()
    else:
        rows[EmployeeEvaluationContext].workspace_id = uuid4()

    async def no_case(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", no_case
    )
    with pytest.raises(InvalidMutation):
        await required_evaluation_observations(
            cast(AsyncSession, session), f.m.request, f.m.release
        )


async def test_legacy_prompt_adds_no_evaluation_binding_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, _ = bound_fixture(version=14)

    async def forbidden(*_args: Any, **_kwargs: Any) -> ApprovedModelPayload | None:
        raise AssertionError("Old prompt unexpectedly issued a new SQL request lookup")

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", forbidden
    )
    async with AsyncSession() as session:
        assert await required_evaluation_observations(session, f.m.request, f.m.release) is None


@pytest.mark.parametrize("historical", [False, True])
async def test_new_prompt_passes_exact_original_scope_reference_and_history_mode(
    monkeypatch: pytest.MonkeyPatch,
    historical: bool,
) -> None:
    f, approved = evaluation_request()
    calls = []
    async with AsyncSession() as session:

        async def bound(
            actual_session: Any, tenant: Any, task: Any, reference: Any, **kwargs: Any
        ) -> ApprovedModelPayload:
            calls.append((tenant, task, reference, kwargs))
            assert actual_session is session
            assert (tenant, task, reference, kwargs) == (
                f.m.request.context.scope.tenant_id,
                f.m.request.context.owner_id,
                f.m.request.input_references[0],
                {"historical": historical},
            )
            return approved

        monkeypatch.setattr(
            "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", bound
        )
        result = await required_evaluation_observations(
            session, f.m.request, f.m.release, historical=historical
        )
        assert result == required_source_observations(approved, f.m.request) and len(calls) == 1


@pytest.mark.parametrize("fault", ["missing", "denied", "wrong_original"])
async def test_new_profile_cannot_proceed_without_its_actual_authoritative_request(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f, _ = evaluation_request()

    async def unbound(*_args: Any, **_kwargs: Any) -> ApprovedModelPayload | None:
        if fault == "denied":
            raise InvalidMutation("Actual Dataset/Task chain refused")
        if fault == "wrong_original":
            return bound_fixture(version=15, case_id="file_verify-N07")[1]
        return None

    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request", unbound
    )
    async with AsyncSession() as session:
        with pytest.raises(InvalidMutation):
            await required_evaluation_observations(session, f.m.request, f.m.release)
