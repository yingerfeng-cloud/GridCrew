"""Use the real resource guard with captured synthetic document governance.

SQL, IAM and environment services are isolated ports. These tests establish the
action/resource mismatch, not historical first failure, authorization or native proof.
The public environment View omits its protected target; its observed non-secret
10-second request cap is retained separately. SQL/IAM/native ports remain isolated.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, InvalidMutation
from gridcrew_application.authoring import VersionedObjectRecord
from gridcrew_application.registry import version_from_snapshot
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_facts import DocumentFactsInput
from gridcrew_contracts.runtime_policies import DataScopePolicyDefinition, RuntimePolicySnapshot
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import RegistryVersion
from gridcrew_persistence import capability_call_checks
from gridcrew_persistence.document_fact_skill_results import SqlDocumentFactSkillResults
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import Task
from gridcrew_persistence.platform_skill_results import _SqlPlatformSkillResults
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from gridcrew_worker_tool.document_fact_skill_execution import TaskDocumentFactSkillExecutor
from sqlalchemy.ext.asyncio import AsyncSession

FIXTURE = Path(__file__).parent / "fixtures/m3_document_governance/captured_case.json"


def _object(value: dict[str, Any]) -> VersionedObjectRecord:
    fields = {}
    for key, item in value.items():
        if key == "kind":
            item = AssetKind(item)
        elif item is not None and (key.endswith("_id") or key == "id"):
            item = UUID(item)
        fields[key] = item
    return VersionedObjectRecord(**fields)


def _case(*, revised: bool) -> SimpleNamespace:
    fixture = json.loads(FIXTURE.read_text())
    snapshot, request_data = fixture["release"], fixture["request"]
    versions: dict[str, RegistryVersion] = {}
    for kind in ("connector", "tool", "skill"):
        original = fixture["registry"][kind]
        assert payload_checksum(original["snapshot"]) == original["checksum"]
        value = deepcopy(original["snapshot"])
        if revised:
            value["version"] = fixture["repaired_references"][kind]["version"]
            if kind == "connector":
                value["definition"]["details"]["required_actions"] = ["connector:read"]
            else:
                value["definition"]["dependencies"] = [
                    versions[d["reference"]["object_id"]].descriptor().to_payload()
                    for d in value["definition"]["dependencies"]
                ]
        checksum = payload_checksum(value)
        expected = fixture["repaired_references"][kind] if revised else original
        assert checksum == expected["checksum"]
        versions[value["object_id"]] = version_from_snapshot(value, checksum)

    environment_view = fixture["environments"]["3" if revised else "2"]
    environment_ref = AssetVersionContract.model_validate(environment_view["reference"])
    connector = next(v for v in versions.values() if v.reference.kind is AssetKind.CONNECTOR)
    skill = next(v for v in versions.values() if v.reference.kind is AssetKind.SKILL)
    assert environment_view["connector"] == connector.descriptor().to_payload()
    for node in snapshot["dependency_manifest"]["nodes"]:
        identity = node["descriptor"]["reference"]["object_id"]
        if identity in versions:
            version = versions[identity]
            node["descriptor"] = version.descriptor().to_payload()
            node["dependencies"] = [d.to_payload() for d in version.definition.dependencies]
        elif identity == str(environment_ref.object_id):
            node["descriptor"]["reference"] = environment_ref.model_dump(mode="json")
            node["dependencies"] = [connector.descriptor().to_payload()]
    for key in ("skills", "tools", "connectors"):
        snapshot["content"][key] = [
            versions[d["reference"]["object_id"]].descriptor().to_payload()
            for d in snapshot["content"][key]
        ]
    snapshot["content"]["environments"] = [environment_ref.model_dump(mode="json")]
    snapshot["dependency_checksum"] = payload_checksum(snapshot["dependency_manifest"])
    request_data["step"]["capability"] = skill.descriptor().to_payload()["reference"]
    # The release is a detached minimal projection, never a replacement persisted decision.
    context = request_data["decision"]["inputs"]["context"]
    context["release"]["checksum"] = payload_checksum(snapshot)
    identity = request_data["decision"]["cognition"]["decision"]["identity"]
    identity["release_checksum"] = context["release"]["checksum"]
    identity["context_checksum"] = payload_checksum(context)
    request = TaskAgentStepRequest.model_validate(request_data)
    c = request.decision.inputs.context
    actor = SimpleNamespace(
        principal_id=c.actor_principal_id,
        actor_type=ActorType.SERVICE,
        authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
        tenant_id=c.scope.tenant_id,
    )
    task = SimpleNamespace(
        id=c.owner_id,
        tenant_id=c.scope.tenant_id,
        organization_id=c.scope.organization_id,
        workspace_id=c.scope.workspace_id,
        owner_principal_id=UUID(snapshot["employee"]["owner_principal_id"]),
    )
    release = SimpleNamespace(
        id=c.release.object_id,
        source_kind="assembly",
        status="executable",
        release_version=c.release.version,
        checksum=payload_checksum(snapshot),
        snapshot=snapshot,
    )
    data = fixture["data_scope_policy"]
    policy = RuntimePolicyVersionRecord(
        RuntimePolicySnapshot.model_validate(data["snapshot"]), data["checksum"]
    )
    assert isinstance(policy.snapshot.definition, DataScopePolicyDefinition)
    assert policy.snapshot.definition.workspace_ids == ()
    environment = SimpleNamespace(
        object=_object(fixture["objects"]["connector_environment"]),
        reference=environment_ref,
        snapshot=SimpleNamespace(
            definition=SimpleNamespace(
                connector=SimpleNamespace(
                    reference=AssetVersionContract.model_validate(
                        environment_view["connector"]["reference"]
                    )
                ),
                target=SimpleNamespace(
                    request_timeout_seconds=fixture["protected_target_observation"][
                        "request_timeout_seconds"
                    ]
                ),
            )
        ),
    )
    registry = SimpleNamespace(
        get_object=AsyncMock(
            side_effect=lambda _s, kind, _id: _object(fixture["objects"][kind.value])
        ),
        get_version=AsyncMock(side_effect=lambda _s, _k, key, _v: versions[str(key)]),
    )

    async def read_graph(subject: Any, *, roots: Any, manifest: Any) -> Any:
        # Explicit Registry I/O port for this detached governance fixture. The
        # production Registry graph's IAM/I/O fences have their own real tests.
        result = {}

        async def load(reference: Any) -> None:
            if reference in result:
                return
            version = versions[str(reference.object_id)]
            expected = manifest[reference]
            assert version.reference == reference
            assert version.descriptor() == expected.descriptor
            assert version.definition.dependencies == expected.dependencies
            obj = await registry.get_object(subject, reference.kind, reference.object_id)
            result[reference] = obj, version
            for child in expected.dependencies:
                await load(child.reference)

        for root in roots:
            await load(root)
        return result

    registry.read_graph = AsyncMock(side_effect=read_graph)
    # Explicitly isolated I/O ports; the production guard itself is not substituted.
    ports: tuple[Any, ...] = (
        None,
        SimpleNamespace(_authorize=AsyncMock(return_value=actor), _authorization=None),
        registry,
        SimpleNamespace(
            get_object=AsyncMock(return_value=_object(fixture["objects"]["data_scope_policy"])),
            get_version=AsyncMock(return_value=policy),
        ),
        SimpleNamespace(
            get_workspace=AsyncMock(
                return_value=SimpleNamespace(
                    id=task.workspace_id,
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    status="active",
                )
            )
        ),
        None,
        SimpleNamespace(get_version=AsyncMock(return_value=environment)),
        None,
    )
    checks = capability_call_checks.SqlCapabilityCallChecks(*ports)
    return SimpleNamespace(
        checks=checks,
        session=SimpleNamespace(scalar=AsyncMock(side_effect=[task, release])),
        request=request,
        parameters=DocumentFactsInput.model_validate_json(
            json.dumps(fixture["parameters"]), strict=True
        ),
        actor=actor,
        connector_actions=json.loads(connector.definition.details_json)["required_actions"],
    )


async def test_frozen_document_connector_requires_an_unbound_artifact_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _case(revised=False)
    assert case.connector_actions == ["artifact:read"]
    permissions = AsyncMock(return_value=case.actor)
    monkeypatch.setattr(capability_call_checks, "require_selected_permission_sets", permissions)
    with pytest.raises(
        InvalidMutation,
        match="Registry requires an action without a concrete read-only resource binding",
    ):
        await case.checks._current(case.session, case.request, case.parameters)
    permissions.assert_not_awaited()


async def test_revised_document_graph_requires_its_concrete_connector_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _case(revised=True)
    assert case.connector_actions == ["connector:read"]
    permissions, final = AsyncMock(return_value=case.actor), AsyncMock(return_value=case.actor)
    monkeypatch.setattr(capability_call_checks, "require_selected_permission_sets", permissions)
    monkeypatch.setattr(capability_call_checks, "require_current_actions", final)
    result = await case.checks._current(case.session, case.request, case.parameters)
    assert final.await_args is not None
    targets = final.await_args.args[2]
    assert {"connector", "connector_environment"} <= {
        target.resource_type for target, _ in targets if target.action == "connector:read"
    }
    assert "artifact:read" not in {target.action for target, _ in targets}
    assert result.parameters == case.parameters
    assert result.capability.version == 3 and result.environment.version == 3
    assert result.timeout_seconds == 10 and result.governance_timeout_seconds == 60

    # The actual Skill timeout accessor uses governance; the Tool cap remains 10.
    @asynccontextmanager
    async def deadline_session() -> AsyncIterator[Any]:
        yield case.session

    monkeypatch.setattr(case.checks, "_sessions", deadline_session)
    skills = cast(SqlDocumentFactSkillResults, SimpleNamespace(_checks=case.checks))
    authorizations_before = case.checks._registrations._authorize.await_count
    assert await _SqlPlatformSkillResults.execution_timeout(skills, case.request) == 60
    assert case.checks._registrations._authorize.await_count == authorizations_before + 1
    case.checks._registrations._authorize.assert_awaited_with(case.session, case.request)
    permissions.assert_awaited_once()
    assert permissions.await_args is not None
    groups, selected_targets = permissions.await_args.args[3:5]
    assert len(groups) == 2 and all(groups)
    assert tuple(targets[: len(selected_targets)]) == selected_targets
    assert any(target.action == "data_scope_policy:read" for target, _ in targets)


@pytest.mark.parametrize("error", [AuthorizationDenied("denied"), asyncio.CancelledError()])
async def test_separate_skill_budget_never_bypasses_permission_or_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    case = _case(revised=True)
    permissions = AsyncMock(side_effect=error)
    final = AsyncMock(return_value=case.actor)
    monkeypatch.setattr(capability_call_checks, "require_selected_permission_sets", permissions)
    monkeypatch.setattr(capability_call_checks, "require_current_actions", final)
    with pytest.raises(type(error)):
        await case.checks._current(case.session, case.request, case.parameters)
    final.assert_not_awaited()


async def test_document_skill_whole_governance_cap_still_cancels_before_nested_tool() -> None:
    entered = asyncio.Event()

    async def wait(*_args: object) -> None:
        entered.set()
        await asyncio.Event().wait()

    # A short explicit port budget tests cancellation without sleeping 60 seconds.
    skills = cast(
        SqlDocumentFactSkillResults,
        SimpleNamespace(
            execution_timeout=AsyncMock(return_value=0.01),
            reuse=AsyncMock(side_effect=wait),
            prepare=AsyncMock(),
        ),
    )
    gateway = SimpleNamespace(execute_and_publish=AsyncMock())
    executor = TaskDocumentFactSkillExecutor(
        skills, cast(TaskDocumentReadGateway, gateway), cast(SqlDocumentToolResults, None)
    )
    with pytest.raises(TimeoutError):
        await executor.execute(_case(revised=True).request)
    assert entered.is_set()
    gateway.execute_and_publish.assert_not_awaited()


async def test_separate_governance_budget_never_extends_the_original_task_deadline() -> None:
    case = _case(revised=True)
    request = case.request.decision.inputs.model_copy(
        update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}
    )
    session = SimpleNamespace(get=AsyncMock())
    with pytest.raises(InvalidMutation, match="current concrete Task and deadline"):
        await _binding(cast(AsyncSession, session), cast(Task, None), request, "reuse")
    session.get.assert_not_awaited()
