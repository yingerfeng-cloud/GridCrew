"""Atomic configuration software checks; no actual PostgreSQL, models or browser acceptance."""

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import _register_exception_handlers, _register_middleware
from gridcrew_api.employee_activation_routes import register_employee_activation_routes
from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    VersionConflict,
)
from gridcrew_application.employee_activations import EmployeeConfigurationUnavailable
from gridcrew_contracts.employee_activations import (
    DisableEmployeeRequest,
    RevokeEmployeeReleaseRequest,
)
from gridcrew_domain.assembly import AssetScope
from gridcrew_domain.release_use import ReleasePurpose, ReleaseUseDenied, require_release_use
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.assembly_models import EmployeeActivationEvent
from gridcrew_persistence.models import (
    AuditEvent,
    DigitalEmployee,
    EmployeeRelease,
    OutboxEvent,
    Workspace,
    WorkspaceMembership,
)
from sqlalchemy import select, update

from tests.fixtures.m3_employee_activations import ActivationFixture


async def test_published_activation_joins_spaces_atomically_and_retries_original_receipt(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    request = await f.activation_request(make_default=True)
    receipt = await f.governance.change(
        f.subject, f.employee, "activate", request, expected_version=1, key="first-activation"
    )
    assert receipt.employee_version == 2 and receipt.default_release_id == request.release_id
    assert set(receipt.joined_workspaces) == set(f.spaces) and len(receipt.transitions) == 2
    assert f.count("employee_workspace_activations") == f.count("employee_activation_events") == 2
    assert f.count("workspace_memberships") == 2
    counts = (f.count("audit_events"), f.count("outbox_events"))
    assert (
        await f.governance.change(
            f.subject, f.employee, "activate", request, expected_version=1, key="first-activation"
        )
        == receipt
    )
    assert await f.governance.get_receipt(f.subject, receipt.operation_id) == receipt
    assert (f.count("audit_events"), f.count("outbox_events")) == counts
    listing = await f.governance.list(f.subject, f.employee)
    assert listing.total == 2 and listing.employee_version == 2
    assert {s.release_id for s in listing.items} == {request.release_id}


async def test_unpublished_or_stale_employee_cannot_create_a_mapping(monkeypatch: Any) -> None:
    f = ActivationFixture(monkeypatch)
    request = await f.activation_request()
    with pytest.raises(InvalidMutation, match="published"):
        await f.governance.change(
            f.subject, f.employee, "activate", request, expected_version=1, key="unpublished"
        )
    assert f.count("workspace_memberships") == f.count("employee_workspace_activations") == 0
    await f.publish()
    with pytest.raises(VersionConflict):
        await f.governance.change(
            f.subject, f.employee, "activate", request, expected_version=2, key="stale"
        )


async def test_rollout_then_rollback_selects_only_explicit_spaces_and_keeps_default_independent(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish(both=True)
    first = await f.activation_request(left=True, make_default=True)
    await f.governance.change(
        f.subject, f.employee, "activate", first, expected_version=1, key="initial-old"
    )
    selected = await f.activation_request(spaces=(f.spaces[0],))
    await f.governance.change(
        f.subject, f.employee, "rollout", selected, expected_version=2, key="one-space"
    )
    inventory = await f.governance.list(f.subject, f.employee)
    assert inventory.default_release_id == first.release_id
    assert {s.workspace_id: s.release_id for s in inventory.items} == {
        f.spaces[0]: selected.release_id,
        f.spaces[1]: first.release_id,
    }
    rollback = await f.activation_request(spaces=(f.spaces[0],), left=True)
    value = await f.governance.change(
        f.subject, f.employee, "rollback", rollback, expected_version=3, key="rollback-old"
    )
    assert value.transitions[0].after.release_id == first.release_id
    assert value.transitions[0].after.revision == 3


async def test_disable_stops_all_mappings_and_revocation_preserves_immutable_release_body(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    request = await f.activation_request()
    await f.governance.change(
        f.subject, f.employee, "activate", request, expected_version=1, key="activate"
    )
    with f.sql.engine.connect() as db:
        before = db.scalar(
            select(EmployeeRelease.snapshot).where(EmployeeRelease.id == request.release_id)
        )
    revoked = await f.governance.change(
        f.subject,
        f.employee,
        "revoke",
        RevokeEmployeeReleaseRequest(
            candidate_checksum=request.candidate_checksum, reason="合成撤销理由"
        ),
        expected_version=2,
        key="revoke",
        release=request.release_id,
    )
    assert revoked.revocation_id is not None and not revoked.transitions
    with f.sql.engine.connect() as db:
        assert (
            db.scalar(
                select(EmployeeRelease.snapshot).where(EmployeeRelease.id == request.release_id)
            )
            == before
        )
    disabled = await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="合成停止新任务"),
        expected_version=3,
        key="disable",
    )
    assert disabled.employee_status == "disabled" and all(
        not t.after.enabled for t in disabled.transitions
    )
    assert f.count("workspace_memberships") == 2
    with f.sql.engine.connect() as db:
        assert db.execute(select(WorkspaceMembership.status)).scalars().all() == [
            "active",
            "active",
        ]


@pytest.mark.parametrize(
    "denied", ["employee_release:activate", "workspace:update", "workspace_membership:manage"]
)
async def test_each_independent_authority_is_required_before_any_business_change(
    monkeypatch: Any, denied: str
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    request = await f.activation_request()
    f.denied_actions.add(denied)
    with pytest.raises(AuthorizationDenied):
        await f.governance.change(
            f.subject, f.employee, "activate", request, expected_version=1, key=denied
        )
    assert (
        f.count("employee_activation_events")
        == f.count("workspace_memberships")
        == f.count("employee_workspace_activations")
        == 0
    )


async def test_activation_does_not_require_the_independent_publish_permission(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    f.denied_actions.add("employee_release:publish")
    receipt = await f.governance.change(
        f.subject,
        f.employee,
        "activate",
        await f.activation_request(),
        expected_version=1,
        key="separate-authority",
    )
    assert receipt.action == "activate" and len(receipt.transitions) == 2


@pytest.mark.parametrize("scope", ["automatic", "workspace_only"])
async def test_automatic_roles_and_single_workspace_grants_cannot_control_an_employee(
    monkeypatch: Any, scope: str
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    setattr(f.iam, scope, True)
    with pytest.raises(AuthorizationDenied):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            await f.activation_request(),
            expected_version=1,
            key=scope,
        )
    assert f.count("employee_workspace_activations") == f.count("workspace_memberships") == 0


async def test_same_key_different_intent_and_stale_per_space_revision_are_conflicts(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    first = await f.activation_request()
    await f.governance.change(
        f.subject, f.employee, "activate", first, expected_version=1, key="stable"
    )
    with pytest.raises(IdempotencyConflict):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            first.model_copy(update={"make_default": True}),
            expected_version=1,
            key="stable",
        )
    with pytest.raises(VersionConflict, match="Workspace activation"):
        await f.governance.change(
            f.subject, f.employee, "rollout", first, expected_version=2, key="stale-space"
        )
    assert f.count("employee_activation_events") == 2


async def test_all_targets_are_checked_before_any_join_or_configuration_write(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    with f.sql.engine.begin() as db:
        db.execute(update(Workspace).where(Workspace.id == f.spaces[1]).values(status="disabled"))
    with pytest.raises(InvalidMutation, match="business workspace"):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            await f.activation_request(),
            expected_version=1,
            key="disabled-second-space",
        )
    assert (
        f.count("employee_workspace_activations")
        == f.count("workspace_memberships")
        == f.count("employee_activation_events")
        == 0
    )
    facts = await f.activations.inventory(f.subject.tenant_id, f.employee)
    assert facts is not None and facts.employee.version == 1


async def test_current_space_revocation_clips_listing_and_prevents_global_disable(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    await f.governance.change(
        f.subject,
        f.employee,
        "activate",
        await f.activation_request(),
        expected_version=1,
        key="initial",
    )
    f.permission_spaces.remove(f.spaces[1])
    visible = await f.governance.list(f.subject, f.employee)
    assert visible.total == 1 and visible.items[0].workspace_id == f.spaces[0]
    with pytest.raises(AuthorizationDenied):
        await f.governance.change(
            f.subject,
            f.employee,
            "disable",
            DisableEmployeeRequest(reason="无越范围停止"),
            expected_version=2,
            key="cannot-disable-hidden-space",
        )
    assert f.count("employee_activation_events") == 2


async def test_permission_change_at_last_source_fence_has_no_business_effect(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    original = f.governance._permissions
    reads = 0

    async def changing(subject: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads == 4:
            f.denied_actions.add("employee_release:activate")
        return await original(subject)

    monkeypatch.setattr(f.governance, "_permissions", changing)
    with pytest.raises(AuthorizationDenied):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            await f.activation_request(),
            expected_version=1,
            key="late-revoke",
        )
    assert reads == 4
    assert (
        f.count("employee_activation_events")
        == f.count("employee_workspace_activations")
        == f.count("workspace_memberships")
        == 0
    )


async def test_outbox_failure_rolls_back_memberships_mappings_events_and_default(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()

    async def failed(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("explicit Outbox failure after SQL changes")

    monkeypatch.setattr("gridcrew_persistence.employee_activations.append_change", failed)
    with pytest.raises(RuntimeError, match="Outbox failure"):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            await f.activation_request(make_default=True),
            expected_version=1,
            key="rolled-back",
        )
    assert (
        f.count("employee_activation_events")
        == f.count("employee_workspace_activations")
        == f.count("workspace_memberships")
        == 0
    )
    with f.sql.engine.connect() as db:
        assert db.scalar(select(DigitalEmployee.active_release_id)) is None
        assert db.scalar(select(DigitalEmployee.version)) == 1


async def test_missing_original_publication_audit_cannot_activate_a_version(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    with f.sql.engine.begin() as db:
        table = f.sql.schema.tables[AuditEvent.__tablename__]
        db.execute(table.delete().where(table.c.action == "employee_release:published"))
    with pytest.raises(InvalidMutation, match="matching atomic audit"):
        await f.governance.change(
            f.subject,
            f.employee,
            "activate",
            await f.activation_request(),
            expected_version=1,
            key="damaged-publication",
        )
    assert f.count("employee_activation_events") == f.count("workspace_memberships") == 0


async def test_dependency_unavailability_does_not_prevent_stop_or_revocation(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    body = await f.activation_request()
    await f.governance.change(
        f.subject, f.employee, "activate", body, expected_version=1, key="initial"
    )
    f.dependencies_available = False
    reads = f.dependency_reads
    value = await f.governance.change(
        f.subject,
        f.employee,
        "disable",
        DisableEmployeeRequest(reason="依赖停用后停止新使用"),
        expected_version=2,
        key="stop",
    )
    assert value.employee_status == "disabled"
    revoked = await f.governance.change(
        f.subject,
        f.employee,
        "revoke",
        RevokeEmployeeReleaseRequest(
            candidate_checksum=body.candidate_checksum, reason="依赖停用后的单向撤销"
        ),
        expected_version=3,
        key="revoke-disabled",
        release=body.release_id,
    )
    assert revoked.revocation_id is not None and f.dependency_reads == reads
    assert (
        await f.governance.change(
            f.subject,
            f.employee,
            "revoke",
            RevokeEmployeeReleaseRequest(
                candidate_checksum=body.candidate_checksum, reason="依赖停用后的单向撤销"
            ),
            expected_version=3,
            key="revoke-disabled",
            release=body.release_id,
        )
        == revoked
    )
    with pytest.raises(ResourceConflict, match="already revoked"):
        await f.governance.change(
            f.subject,
            f.employee,
            "revoke",
            RevokeEmployeeReleaseRequest(
                candidate_checksum=body.candidate_checksum, reason="再次撤销"
            ),
            expected_version=4,
            key="revoke-again",
            release=body.release_id,
        )


async def test_removed_membership_cannot_be_implicitly_restored_by_another_activation(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    await f.governance.change(
        f.subject,
        f.employee,
        "activate",
        await f.activation_request(),
        expected_version=1,
        key="joined",
    )
    with f.sql.engine.begin() as db:
        db.execute(
            update(WorkspaceMembership)
            .where(WorkspaceMembership.workspace_id == f.spaces[0])
            .values(status="disabled")
        )
    with pytest.raises(AuthorizationDenied, match="removed workspace membership"):
        await f.governance.change(
            f.subject,
            f.employee,
            "rollout",
            await f.activation_request(),
            expected_version=2,
            key="cannot-rejoin",
        )
    assert f.count("employee_activation_events") == 2


@pytest.mark.parametrize("source", ["audit", "event", "outbox", "membership"])
async def test_actual_atomic_receipt_refuses_missing_original_facts(
    monkeypatch: Any, source: str
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    value = await f.governance.change(
        f.subject,
        f.employee,
        "activate",
        await f.activation_request(),
        expected_version=1,
        key="atomic",
    )
    model = {
        "audit": AuditEvent,
        "event": EmployeeActivationEvent,
        "outbox": OutboxEvent,
        "membership": WorkspaceMembership,
    }[source]
    with f.sql.engine.begin() as db:
        table = f.sql.schema.tables[model.__tablename__]
        if source == "audit":
            db.execute(table.delete().where(table.c.object_id == value.operation_id))
        elif source == "outbox":
            db.execute(
                table.update().where(table.c.aggregate_id == value.operation_id).values(payload={})
            )
        else:
            db.execute(table.delete())
    with pytest.raises((InvalidMutation, ValueError)):
        await f.governance.get_receipt(f.subject, value.operation_id)


async def test_formal_qualification_requires_current_workspace_membership_without_default_fallback(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    request = await f.activation_request(spaces=(f.spaces[0],), make_default=True)
    await f.governance.change(
        f.subject, f.employee, "activate", request, expected_version=1, key="explicit-space"
    )

    async def qualify(workspace: Any) -> None:
        qualified = await f.qualification.get_release_qualification(
            f.subject.tenant_id, request.release_id, workspace_id=workspace
        )
        assert qualified is not None
        require_release_use(
            qualified.facts,
            purpose=ReleasePurpose.FORMAL,
            scope=AssetScope(f.subject.tenant_id, qualified.record.organization_id, workspace),
            employee_id=f.employee,
            actor_principal_id=f.right.candidate.receipt.snapshot.employee.principal_id,
            environment="test",
            evaluation_context_id=None,
        )

    await qualify(f.spaces[0])
    with pytest.raises(ReleaseUseDenied):
        await qualify(f.spaces[1])
    with f.sql.engine.begin() as db:
        db.execute(
            update(WorkspaceMembership)
            .where(WorkspaceMembership.workspace_id == f.spaces[0])
            .values(status="disabled")
        )
    with pytest.raises(ReleaseUseDenied):
        await qualify(f.spaces[0])
    # The pointer remains historical; it cannot restore the removed explicit scope.
    with f.sql.engine.connect() as db:
        assert db.scalar(select(DigitalEmployee.active_release_id)) == request.release_id


async def test_real_asgi_configuration_routes_commit_receipts_and_keep_errors_private(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish(both=True)
    app = FastAPI()
    app.state.runtime = SimpleNamespace(observability=create_noop_observability())
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    _register_exception_handlers(app)
    _register_middleware(app)

    async def subject() -> Any:
        return f.subject

    monkeypatch.setattr(
        "gridcrew_api.employee_activation_routes.activation_service", lambda request: f.governance
    )
    register_employee_activation_routes(app, subject)
    root = f"/api/v1/digital-employees/{f.employee}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(root + "/workspace-activations")
        assert response.status_code == 200 and response.json()["total"] == 0
        assert response.headers["etag"] == '"1"' and response.headers["cache-control"] == "no-store"
        version = 1
        for path, action, left in [
            ("workspace-activations", "activate", False),
            ("rollouts", "rollout", False),
            ("rollbacks", "rollback", True),
        ]:
            body = (await f.activation_request(left=left)).model_dump(mode="json")
            response = await client.post(
                root + "/" + path,
                json=body,
                headers={"If-Match": f'"{version}"', "Idempotency-Key": "asgi-" + path},
            )
            assert response.status_code == 200, response.text
            assert (
                response.json()["action"] == action
                and response.json()["employee_version"] == version + 1
            )
            location = response.headers["location"]
            assert (await client.get(location)).json() == response.json()
            assert "cookie" in response.headers["vary"].lower()
            version += 1
        candidate = f.right.candidate.receipt
        response = await client.post(
            f"/api/v1/employee-releases/{candidate.release_id}/revocations",
            json={"candidate_checksum": candidate.checksum, "reason": "合成接口撤销"},
            headers={"If-Match": f'"{version}"', "Idempotency-Key": "asgi-revoke"},
        )
        assert response.status_code == 200 and response.json()["revocation_id"] is not None
        version += 1
        response = await client.post(
            root + "/disable-requests",
            json={"reason": "合成接口停止新使用"},
            headers={"If-Match": f'"{version}"', "Idempotency-Key": "asgi-disable"},
        )
        assert response.status_code == 200 and response.json()["employee_status"] == "disabled"
        for injected in (
            {"passed": True},
            {"tenant_id": str(f.subject.tenant_id)},
            {"employee_status": "active"},
        ):
            response = await client.post(
                root + "/disable-requests",
                json={"reason": "无客户端决定", **injected},
                headers={"If-Match": '"6"', "Idempotency-Key": "invalid"},
            )
            assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
        response = await client.post(
            root + "/disable-requests",
            json={"reason": "缺少修订"},
            headers={"Idempotency-Key": "missing-if-match"},
        )
        assert response.status_code == 422
        f.iam.revoked = True
        response = await client.get(location)
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


async def test_stopping_selected_spaces_preserves_other_mappings_and_employee_status(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    await f.publish()
    body = await f.activation_request()
    await f.governance.change(
        f.subject, f.employee, "activate", body, expected_version=1, key="all-spaces"
    )
    current = await f.activation_request(spaces=(f.spaces[0],))
    stop = DisableEmployeeRequest(
        reason="仅停止所选空间的新使用", stop_employee=False, targets=current.targets
    )
    receipt = await f.governance.change(
        f.subject, f.employee, "disable", stop, expected_version=2, key="one-space-stop"
    )
    assert (
        not receipt.stop_employee
        and receipt.employee_status == "active"
        and len(receipt.transitions) == 1
    )
    inventory = await f.governance.list(f.subject, f.employee)
    assert {s.workspace_id: s.enabled for s in inventory.items} == {
        f.spaces[0]: False,
        f.spaces[1]: True,
    }
    assert (
        await f.governance.change(
            f.subject, f.employee, "disable", stop, expected_version=2, key="one-space-stop"
        )
        == receipt
    )


async def test_bounded_source_timeout_does_not_report_a_completed_configuration(
    monkeypatch: Any,
) -> None:
    f = ActivationFixture(monkeypatch)
    original = f.activations.inventory

    async def delayed(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.05)
        return await original(*args, **kwargs)

    monkeypatch.setattr(f.activations, "inventory", delayed)
    monkeypatch.setattr("gridcrew_application.employee_activations.CONFIGURATION_SECONDS", 0.001)
    with pytest.raises(EmployeeConfigurationUnavailable):
        await f.governance.change(
            f.subject,
            f.employee,
            "disable",
            DisableEmployeeRequest(reason="有界来源核验"),
            expected_version=1,
            key="timeout",
        )
    assert (
        f.count("employee_activation_events")
        == f.count("workspace_memberships")
        == f.count("outbox_events")
        == 0
    )
