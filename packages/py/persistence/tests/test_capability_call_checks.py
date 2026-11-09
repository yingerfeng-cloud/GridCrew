"""Actual source, typed materialization, IAM and selected policies; no sends or fake results."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
    policy_checksum,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import capability_call_checks
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.models import AuditEvent, OutboxEvent
from gridcrew_persistence.selected_permissions import require_selected_permission_sets
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_calls import ACTIONS, call_fixture


@pytest.mark.parametrize("tool,document", [(False, False), (True, False), (False, True)])
async def test_executor_selection_reads_exact_metadata_without_materializing_outputs(
    monkeypatch: pytest.MonkeyPatch, tool: bool, document: bool
) -> None:
    f = await call_fixture(monkeypatch, tool=tool, document=document)
    request = f.f.request
    before = {model: len(rows) for model, rows in f.f.rows.items()}
    reader = f.f.writer._source

    async def no_source_read(*_: object, **__: object) -> None:
        raise AssertionError("Selecting an executor must not read source or output bytes")

    monkeypatch.setattr(reader, "read_execution", no_source_read)
    binding = await f.checks.select_binding(request)
    record = f.f.f.d.records[request.step.capability.object_id]
    assert binding == record.definition.binding
    assert {model: len(rows) for model, rows in f.f.rows.items()} == before
    assert not f.f.rows.get(AuditEvent) and not f.f.rows.get(OutboxEvent)


async def test_executor_selection_denies_current_task_permission_before_registry_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    f.f.f.original_grants = ()
    registry = f.f.f.d.registry
    registry.get_version.reset_mock()
    with pytest.raises(AuthorizationDenied):
        await f.checks.select_binding(f.f.request)
    registry.get_version.assert_not_awaited()
    assert not f.f.rows.get(AuditEvent) and not f.f.rows.get(OutboxEvent)


async def test_executor_selection_rejects_another_actual_registry_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    d = f.f.f.d
    d.registry.get_version.side_effect = None
    d.registry.get_version.return_value = d.records[d.tool.object_id]
    with pytest.raises(InvalidMutation, match="exact pinned capability"):
        await f.checks.select_binding(f.f.request)
    assert not f.f.rows.get(AuditEvent) and not f.f.rows.get(OutboxEvent)


@pytest.mark.parametrize("tool,document", [(False, False), (True, False), (False, True)])
async def test_current_metadata_uses_one_pinned_registry_graph(
    monkeypatch: pytest.MonkeyPatch, tool: bool, document: bool
) -> None:
    f = await call_fixture(monkeypatch, tool=tool, document=document)
    request = f.f.request
    checked = await f.checks.check(request)
    registry = f.f.f.d.registry
    registry.read_graph.reset_mock()
    async with f.f as session:
        assert (
            await f.checks._current(cast(AsyncSession, session), request, checked.parameters)
            == checked
        )
    registry.read_graph.assert_awaited_once()
    assert registry.read_graph.await_args.kwargs["roots"] == (
        asset_reference_from_contract(request.step.capability),
    )


@pytest.mark.parametrize("tool", [False, True])
async def test_original_parameters_require_current_and_selected_actual_resource_permissions(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    f = await call_fixture(monkeypatch, tool=tool)
    before = {model: len(rows) for model, rows in f.f.rows.items()}
    checked = await f.checks.check(f.f.request)
    assert checked.capability == f.f.request.step.capability
    assert isinstance(checked.parameters, FileInspectionInput)
    assert checked.parameter_checksum == payload_checksum(
        checked.parameters.model_dump(mode="json")
    )
    assert checked.parameters.artifact == f.f.f.d.m.references[1]
    assert checked.context.principal_id == f.f.f.original_actor.principal_id
    assert checked.environment is None and checked.timeout_seconds == 60
    assert {model: len(rows) for model, rows in f.f.rows.items()} == before
    assert not f.f.rows.get(AuditEvent) and not f.f.rows.get(OutboxEvent)


@pytest.mark.parametrize("action", [a for a in ACTIONS if a != "connector:read"])
async def test_broad_selected_policy_cannot_grant_an_action_revoked_from_current_iam(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await call_fixture(monkeypatch)
    f.f.f.original_grants = (
        *(
            replace(
                g,
                actions=tuple(a for a in g.actions if a != action),
                checksum=policy_checksum(
                    effect="allow",
                    actions=tuple(a for a in g.actions if a != action),
                    conditions={},
                ),
            )
            for g in f.f.f.original_grants
        ),
    )
    with pytest.raises(AuthorizationDenied):
        await f.checks.check(f.f.request)
    assert not f.f.rows.get(AuditEvent)


@pytest.mark.parametrize(
    "change",
    ["checksum", "deny", "missing_download", "workspace_condition", "wrong_scope", "unavailable"],
)
async def test_iam_alone_cannot_bypass_changed_or_nonpermitting_selected_policy(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await call_fixture(monkeypatch)
    row = f.permission
    if change == "checksum":
        row.checksum = "f" * 64
    elif change == "deny":
        row.effect = "deny"
    elif change == "missing_download":
        row.actions = [a for a in row.actions if a != "artifact:download"]
    elif change == "workspace_condition":
        row.conditions = {"workspace": {"in": [str(uuid4())]}}
    elif change == "wrong_scope":
        row.tenant_id = uuid4()
    else:
        f.f.rows[type(row)] = []
    # Content mutations cannot keep the frozen checksum. Both drift and denial are closed.
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.checks.check(f.f.request)


@pytest.mark.parametrize(
    "change",
    [
        "disabled_workspace",
        "release_status",
        "release_hash",
        "policy_disabled",
        "file_size",
        "wrong_artifact_scope",
    ],
)
async def test_live_resource_metadata_and_fixed_parameter_values_are_rechecked(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await call_fixture(monkeypatch)
    if change == "disabled_workspace":
        f.workspace = replace(f.workspace, status="disabled")
    elif change == "release_status":
        f.f.f.release.status = "disabled"
    elif change == "release_hash":
        f.f.f.release.checksum = "f" * 64
    elif change == "policy_disabled":
        f.f.f.d.policies.get_object.return_value = replace(
            f.f.f.d.policies.get_object.return_value, status="disabled"
        )
    elif change == "file_size":
        old = f.f.f.d.list_versions

        async def versions(subject: object, identity: UUID) -> tuple[object, ...]:
            result = await old(subject, identity)
            cast(SimpleNamespace, result[0]).size_bytes += 1
            return result

        f.f.f.d.artifacts.list_versions.side_effect = versions
    else:
        old_artifact = f.f.f.d.get_artifact

        async def artifact(subject: object, identity: UUID) -> object:
            result = cast(SimpleNamespace, await old_artifact(subject, identity))
            result.workspace_id = uuid4()
            return result

        f.f.f.d.artifacts.get_artifact.side_effect = artifact
    with pytest.raises((InvalidMutation, ValueError)):
        await f.checks.check(f.f.request)


async def test_nested_parameters_are_projected_from_original_skill_after_parent_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    await f.f.writer.register(f.f.request)
    ledger = SqlCapabilityAttempts(
        cast(async_sessionmaker[AsyncSession], f.f), f.f.writer, f.f, f.nested
    )
    await ledger.admit(f.f.request)
    request = TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool)
    parent = await f.checks.check(f.f.request)
    child = await f.checks.check_nested(request)
    assert child.capability == request.tool and child.parameters == parent.parameters
    assert child.parameter_checksum == parent.parameter_checksum
    assert child.subject == parent.subject


@pytest.mark.parametrize("case", ["deny", "missing_action", "condition"])
async def test_valid_frozen_selected_policy_can_still_deny_a_broad_iam_role(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    f = await call_fixture(
        monkeypatch,
        selected_effect="deny" if case == "deny" else "allow",
        selected_actions=tuple(a for a in ACTIONS if a != "artifact:download")
        if case == "missing_action"
        else ACTIONS,
        selected_conditions={"resource_status": ["disabled"]} if case == "condition" else None,
    )
    with pytest.raises(AuthorizationDenied, match="Selected policies"):
        await f.checks.check(f.f.request)


@pytest.mark.parametrize("tool", [False, True])
async def test_document_call_binds_the_pinned_connector_environment_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    from gridcrew_contracts.document_connector import DocumentReadInput
    from gridcrew_contracts.platform_skills import DocumentCitationInput

    f = await call_fixture(monkeypatch, document=True, tool=tool)
    checked = await f.checks.check(f.f.request)
    assert isinstance(checked.parameters, DocumentReadInput if tool else DocumentCitationInput)
    assert checked.environment == f.environments.get_version.return_value.reference
    assert checked.timeout_seconds == 30
    assert all(
        call.kwargs == {"writing": True} for call in f.environments.get_version.call_args_list
    )


@pytest.mark.parametrize(
    "change", ["disabled", "different_version", "different_connector", "permission"]
)
async def test_document_call_rejects_unavailable_environment_or_connector_permission(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await call_fixture(monkeypatch, document=True)
    environment = f.environments.get_version.return_value
    if change == "disabled":
        f.environments.get_version.return_value = replace(
            environment, object=replace(environment.object, status="disabled")
        )
    elif change == "different_version":
        version = environment.snapshot.model_copy(update={"version": 2})
        f.environments.get_version.return_value = replace(
            environment,
            snapshot=version,
            checksum=payload_checksum(version.model_dump(mode="json")),
        )
    elif change == "different_connector":
        # Explicit invalid service witness; the real environment service validates exact pins too.
        f.environments.get_version.return_value = type(
            "ChangedEnvironment",
            (),
            {
                "reference": environment.reference,
                "object": environment.object,
                "snapshot": environment.snapshot.model_copy(
                    update={
                        "definition": environment.snapshot.definition.model_copy(
                            update={
                                "connector": environment.snapshot.definition.connector.model_copy(
                                    update={"reference": f.f.f.d.tool}
                                )
                            }
                        )
                    }
                ),
            },
        )()
    else:
        f.f.f.original_grants = tuple(
            replace(
                g,
                actions=tuple(a for a in g.actions if a != "connector:read"),
                checksum=policy_checksum(
                    effect=g.effect,
                    actions=tuple(a for a in g.actions if a != "connector:read"),
                    conditions=dict(g.conditions),
                ),
            )
            for g in f.f.f.original_grants
        )
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.checks.check(f.f.request)


@pytest.mark.parametrize("document", [False, True])
async def test_nested_native_probe_cannot_hide_a_mid_probe_resource_permission_revocation(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await call_fixture(monkeypatch, document=document)
    await f.f.writer.register(f.f.request)
    await SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f.f), f.f.writer, f.f).admit(
        f.f.request
    )
    original = f.f.native_attempt

    async def probe(
        binding: ModelExecutionBinding, parent: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        proof = await original(binding, parent)
        action = "connector:read" if document else "artifact:download"
        f.f.f.original_grants = tuple(
            replace(
                g,
                actions=tuple(a for a in g.actions if a != action),
                checksum=policy_checksum(
                    effect=g.effect,
                    actions=tuple(a for a in g.actions if a != action),
                    conditions=dict(g.conditions),
                ),
            )
            for g in f.f.f.original_grants
        )
        return proof

    monkeypatch.setattr(f.f, "native_attempt", probe)
    with pytest.raises(AuthorizationDenied):
        await f.checks.check_nested(
            TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool)
        )


async def test_citation_nested_tool_gets_document_only_from_original_parent_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_contracts.document_connector import DocumentReadInput
    from gridcrew_contracts.platform_skills import DocumentCitationInput

    f = await call_fixture(monkeypatch, document=True)
    await f.f.writer.register(f.f.request)
    await SqlCapabilityAttempts(cast(async_sessionmaker[AsyncSession], f.f), f.f.writer, f.f).admit(
        f.f.request
    )
    parent = await f.checks.check(f.f.request)
    child = await f.checks.check_nested(
        TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool)
    )
    assert isinstance(parent.parameters, DocumentCitationInput)
    assert (
        isinstance(child.parameters, DocumentReadInput)
        and child.parameters == parent.parameters.document
    )
    assert child.parameter_checksum != parent.parameter_checksum
    assert child.environment == parent.environment


@pytest.mark.parametrize(
    "action,allowed",
    [
        ("artifact:download", True),
        ("tool:read", True),
        ("artifact:create", False),
        ("unregistered:execute", False),
    ],
)
async def test_registry_required_actions_must_bind_to_actual_read_only_resources(
    monkeypatch: pytest.MonkeyPatch, action: str, allowed: bool
) -> None:
    f = await call_fixture(monkeypatch, required_actions=(action,))
    if allowed:
        await f.checks.check(f.f.request)
    else:
        with pytest.raises(InvalidMutation, match="concrete read-only resource"):
            await f.checks.check(f.f.request)


async def test_caller_supplied_prior_receipt_is_not_an_output_materialization_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch, dependent=True)
    with pytest.raises(InvalidMutation, match="persisted output and receipt proof"):
        await f.checks.check(f.f.request)
    assert not f.f.rows.get(AuditEvent)


async def test_final_iam_snapshot_rechecks_earlier_actions_after_later_resource_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await call_fixture(monkeypatch)
    original_selected = require_selected_permission_sets
    original_current = f.checks._current
    passes = 0
    download_allows = 0

    async def current(*args: Any, **kwargs: Any) -> Any:
        nonlocal passes
        passes += 1
        return await original_current(*args, **kwargs)

    async def selected(*args: Any, **kwargs: Any) -> Any:
        nonlocal download_allows
        context = await original_selected(*args, **kwargs)
        targets = args[4]
        if passes == 2 and any(t.action == "artifact:download" for t, _ in targets):
            # The complete selected-policy/IAM pass really allowed the later download;
            # revoke the earlier action before _current's final fresh action snapshot.
            download_allows += 1
            f.f.f.original_grants = tuple(
                replace(
                    g,
                    actions=tuple(a for a in g.actions if a != "execution:operate"),
                    checksum=policy_checksum(
                        effect=g.effect,
                        actions=tuple(a for a in g.actions if a != "execution:operate"),
                        conditions=dict(g.conditions),
                    ),
                )
                for g in f.f.f.original_grants
            )
        return context

    monkeypatch.setattr(capability_call_checks, "require_selected_permission_sets", selected)
    monkeypatch.setattr(f.checks, "_current", current)
    with pytest.raises(AuthorizationDenied, match="Final current action"):
        await f.checks.check(f.f.request)
    assert passes == 2 and download_allows == 1
