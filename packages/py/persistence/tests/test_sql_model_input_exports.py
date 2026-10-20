"""Export gate composition with explicit SQL/policy/source doubles; no native or provider proof."""

from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ArtifactRecord,
    AuthorizationDenied,
    InvalidMutation,
    WorkspaceRecord,
)
from gridcrew_application.policy import Action, policy_checksum
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_model_export_store import ExportPolicyFixture as Fixture


async def test_frozen_source_requires_explicit_export_and_current_verified_lineage() -> None:
    f = Fixture()
    await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and f.events[-1] == "lineage"


async def test_input_revision_requires_same_current_frozen_export_policies() -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, uuid4())
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value
    assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    ["initial", "zero", "actor", "tenant", "release", "policy", "workspace", "selected", "revoked"],
)
async def test_revision_export_cannot_bypass_scope_or_selected_policies(change: str) -> None:
    f = Fixture()
    request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"input_revision": 2})}
    )
    identity = uuid4()
    if change == "initial":
        request = f.request
    elif change == "zero":
        identity = UUID(int=0)
    elif change == "actor":
        request = request.model_copy(
            update={"context": request.context.model_copy(update={"actor_principal_id": uuid4()})}
        )
    elif change == "tenant":
        request = request.model_copy(
            update={
                "context": request.context.model_copy(
                    update={
                        "scope": request.context.scope.model_copy(update={"tenant_id": uuid4()})
                    }
                )
            }
        )
    elif change == "release":
        f.release.checksum = "e" * 64
    elif change == "policy":
        f.policy_status = "disabled"
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "selected":
        f.permission_row.actions = [Action.ARTIFACT_READ.value]
    else:
        f.denied = Action.MODEL_INPUT_EXPORT.value
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.proof.verify_revision_export(cast(AsyncSession, f), f.subject, request, identity)


async def test_frozen_case_input_checks_task_goal_without_claiming_connector_origin() -> None:
    f = Fixture(case_input=True)
    await f.verify()
    assert "lineage" not in f.events
    f.task.goal = "unapproved-replacement"
    with pytest.raises(InvalidMutation, match="different Task goal"):
        await f.verify()


@pytest.mark.parametrize("denied", ["model_input:export", "policy:read", "data-policy", "source"])
async def test_current_permission_revocation_is_not_overridden_by_fixed_versions(
    denied: str,
) -> None:
    f = Fixture()
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    if denied != "source":
        assert "lineage" not in f.events


@pytest.mark.parametrize(
    "change",
    [
        "release",
        "data_policy",
        "policy_sha",
        "workspace",
        "artifact",
        "lineage",
        "selected_export",
        "selected_deny",
    ],
)
async def test_changed_or_incomplete_scopes_policies_and_lineage_reject_export(change: str) -> None:
    f = Fixture()
    if change == "release":
        f.release.checksum = "f" * 64
    elif change == "data_policy":
        f.policy_status = "disabled"
    elif change == "policy_sha":
        f.policy_checksum = "f" * 64
    elif change == "workspace":
        f.workspace = WorkspaceRecord(
            uuid4(), f.tenant, f.organization, "other", "Other", "active", 1
        )
    elif change == "artifact":
        f.artifact = ArtifactRecord(
            f.reference.artifact_id,
            f.tenant,
            f.organization,
            uuid4(),
            "other",
            "Other",
            "active",
            1,
            1,
        )
    elif change == "lineage":
        f.registration_id = None
    else:
        f.permission_row.effect = "deny" if change == "selected_deny" else "allow"
        f.permission_row.actions = (
            [Action.MODEL_INPUT_EXPORT.value]
            if change == "selected_deny"
            else [Action.ARTIFACT_DOWNLOAD.value]
        )
        # An immutable selected checksum cannot be reinterpreted as another action or effect.
        f.permission_row.checksum = policy_checksum(
            effect=f.permission_row.effect, actions=f.permission_row.actions, conditions={}
        )
    with pytest.raises(InvalidMutation):
        await f.verify()


def resign_selected_policy(f: Fixture, *, effect: str, conditions: dict[str, object]) -> None:
    """Construct a different internally consistent frozen fixture before evaluation."""
    import copy

    f.permission_row.effect, f.permission_row.conditions = effect, conditions
    f.permission_row.checksum = policy_checksum(
        effect=effect, actions=f.permission_row.actions, conditions=conditions
    )
    permission = f.permission.model_copy(update={"checksum": f.permission_row.checksum})
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"permission_policies": (permission,)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    f.policy_checksum = payload_checksum(f.policy.model_dump(mode="json"))
    body = copy.deepcopy(f.release.snapshot)

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if value.get("kind") == "permission_policy":
                value["checksum"] = permission.checksum
            elif value.get("kind") == "data_scope_policy":
                value["checksum"] = f.policy_checksum
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(body)
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    parsed = AssembledReleaseSnapshot.model_validate(body)
    f.release.snapshot = parsed.model_dump(mode="json")
    f.release.checksum = payload_checksum(f.release.snapshot)
    release_ref = f.request.context.release.model_copy(update={"checksum": f.release.checksum})
    f.request = f.request.model_copy(
        update={"context": f.request.context.model_copy(update={"release": release_ref})}
    )


@pytest.mark.parametrize("effect,conditions", [("deny", {}), ("allow", {"actor_type": ["human"]})])
async def test_valid_frozen_deny_or_condition_restricts_a_current_export_grant(
    effect: str, conditions: dict[str, object]
) -> None:
    f = Fixture()
    resign_selected_policy(f, effect=effect, conditions=conditions)
    with pytest.raises(AuthorizationDenied):
        await f.verify()
    assert f.events[0] == Action.MODEL_INPUT_EXPORT.value and "lineage" not in f.events


async def test_valid_fixed_data_scope_still_restricts_the_task_workspace() -> None:
    f = Fixture()
    definition = cast(DataScopePolicyDefinition, f.policy.definition).model_copy(
        update={"workspace_ids": (uuid4(),)}
    )
    f.policy = f.policy.model_copy(update={"definition": definition})
    resign_selected_policy(f, effect="allow", conditions={})
    with pytest.raises(InvalidMutation, match="outside the current workspace"):
        await f.verify()
    assert "lineage" not in f.events


@pytest.mark.parametrize("change", ["actor", "tenant", "reference"])
async def test_foreign_subject_or_unrequested_input_is_rejected_before_authorization(
    change: str,
) -> None:
    from dataclasses import replace

    f = Fixture()
    if change == "actor":
        f.subject = replace(f.subject, principal_id=uuid4())
    elif change == "tenant":
        f.subject = replace(f.subject, tenant_id=uuid4())
    else:
        f.reference = f.reference.model_copy(update={"artifact_id": uuid4()})
    with pytest.raises(InvalidMutation):
        await f.verify()
    assert not f.events


@pytest.mark.parametrize("denied", [False, True])
async def test_real_export_adapter_composes_before_target_and_sending_day(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    from dataclasses import replace

    from gridcrew_persistence.models import ActivityOperation
    from test_model_call_authority import Fixture as AuthorityFixture

    f, authority = Fixture(), AuthorityFixture()
    scope = f.request.context.scope
    authority.request = f.request
    authority.grant = replace(
        authority.grant,
        context=f.context,
        organization_id=scope.organization_id,
        workspace_id=scope.workspace_id,
        model_policy_reference=f.request.policy,
    )
    authority.operation.request_hash = f.request.request_hash
    authority.operation.tenant_id, authority.operation.task_id = f.tenant, f.task.id

    async def scalar(query: Any) -> Any:
        return (
            authority.operation
            if query.column_descriptions[0]["entity"] is ActivityOperation
            else await f.scalar(query)
        )

    async def download(*_: object) -> object:
        authority.events.append("artifact")
        return f.source

    monkeypatch.setattr(authority, "scalar", scalar)
    monkeypatch.setattr(authority, "download", download)
    authority.authority._export = f.proof
    if denied:
        f.denied = Action.MODEL_INPUT_EXPORT.value
        with pytest.raises(AuthorizationDenied):
            await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert "target" not in authority.events and "calendar" not in authority.events
    else:
        await authority.authority.authorize(cast(AsyncSession, authority), f.request, "send")
        assert authority.events[-2:] == ["target", "calendar"] and f.events[-1] == "lineage"
