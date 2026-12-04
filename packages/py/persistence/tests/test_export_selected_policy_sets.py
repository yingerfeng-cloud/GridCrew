"""Actual export adapter and selected-set evaluator over explicit local SQLite/IAM ports."""

from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, AuthorizationDenied, InvalidMutation
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_persistence import models as m
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tests.test_m3_selected_permission_sets import case as case
from tests.test_m3_selected_permission_sets import snapshots


async def adapter(case: SimpleNamespace) -> tuple[SqlModelInputExportProof, ActorContext]:
    target, attrs = case.targets[0]
    subject = case.subject
    context, decision = await case.authorization.authorize(
        principal_id=subject.principal_id,
        actor_type=subject.actor_type,
        authentication_method=subject.authentication_method,
        tenant_id=subject.tenant_id,
        request=target,
        resource=attrs,
        source_fingerprint=subject.source_fingerprint,
        correlation_id=subject.correlation_id,
        trace_id=subject.trace_id,
    )
    assert context is not None and decision.allowed
    proof = object.__new__(SqlModelInputExportProof)
    proof._authorization = case.authorization
    case.iam_queries.clear()
    case.port.queries.clear()
    return proof, context


async def selected(
    proof: SqlModelInputExportProof,
    case: SimpleNamespace,
    context: ActorContext,
) -> None:
    target, attrs = case.targets[0]
    await proof._selected_permissions(
        cast(AsyncSession, case.port),
        case.subject,
        context,
        case.groups,
        target,
        attrs,
    )


async def test_export_adapter_keeps_both_group_intersections_and_current_capture_positions(
    case: SimpleNamespace,
) -> None:
    proof, context = await adapter(case)
    with capture_authorizations() as capture:
        await selected(proof, case, context)
    assert snapshots(case) == 2 and len(case.port.queries) == 2
    checks = [check for check in capture.checks if check.origin == "selected_policy"]
    assert len(checks) == 2
    for check, refs in zip(checks, case.groups, strict=True):
        assert check.allowed and check.action == case.targets[0][0].action
        snapshot = capture.snapshots[check.snapshot_checksum]
        assert {grant.policy_id for grant in snapshot.grants} == {ref.object_id for ref in refs}


@pytest.mark.parametrize("group", [0, 1])
async def test_export_adapter_never_unions_a_denying_group(
    case: SimpleNamespace, group: int
) -> None:
    proof, context = await adapter(case)
    denied = case.policy(effect="deny", actions=(case.targets[0][0].action,))
    groups = list(case.groups)
    groups[group] = (denied,)
    case.groups = tuple(groups)
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await selected(proof, case, context)
    assert any(check.origin == "selected_policy" and not check.allowed for check in capture.checks)


@pytest.mark.parametrize("group", [0, 1])
async def test_export_adapter_rejects_each_empty_group_before_policy_io(
    case: SimpleNamespace,
    group: int,
) -> None:
    proof, context = await adapter(case)
    groups = list(case.groups)
    groups[group] = ()
    case.groups = tuple(groups)
    with pytest.raises(AuthorizationDenied):
        await selected(proof, case, context)
    assert snapshots(case) == 0 and not case.port.queries


@pytest.mark.parametrize("change", ["kind", "tenant", "organization", "workspace"])
async def test_export_adapter_never_admits_unsupported_permission_references(
    case: SimpleNamespace,
    change: str,
) -> None:
    proof, context = await adapter(case)
    ref = case.groups[0][0]
    if change == "kind":
        ref = ref.model_copy(update={"kind": "tool"})
    else:
        ref = ref.model_copy(
            update={"scope": ref.scope.model_copy(update={change + "_id": uuid4()})}
        )
    case.groups = ((ref,), case.groups[1])
    with pytest.raises(InvalidMutation):
        await selected(proof, case, context)
    assert snapshots(case) == 0 and not case.port.queries


@pytest.mark.parametrize("change", ["membership", "actor_type"])
async def test_export_adapter_rechecks_current_authority_after_all_fixed_policy_io(
    case: SimpleNamespace,
    change: str,
) -> None:
    proof, context = await adapter(case)

    def revoke() -> None:
        with Session(case.engine) as session:
            if change == "membership":
                session.execute(update(m.TenantMembership).values(status="disabled"))
            else:
                session.execute(update(m.Principal).values(actor_type="human"))
            session.commit()

    case.port.after_read = revoke
    with capture_authorizations() as capture, pytest.raises(AuthorizationDenied):
        await selected(proof, case, context)
    assert snapshots(case) == 2 and len(case.port.queries) == 2
    assert not any(check.origin == "selected_policy" for check in capture.checks)


async def test_export_adapter_uses_the_final_actual_membership_in_selected_checks(
    case: SimpleNamespace,
) -> None:
    proof, context = await adapter(case)
    membership = uuid4()

    def update_membership() -> None:
        with Session(case.engine) as session:
            session.execute(update(m.TenantMembership).values(id=membership))
            session.commit()

    case.port.after_read = update_membership
    with capture_authorizations() as capture:
        await selected(proof, case, context)
    selected_checks = [check for check in capture.checks if check.origin == "selected_policy"]
    assert len(selected_checks) == 2
    assert all(
        capture.snapshots[check.snapshot_checksum].actor.membership_id == membership
        for check in selected_checks
    )
    assert membership != context.membership_id


async def test_export_adapter_retains_the_original_context_actor_guard(
    case: SimpleNamespace,
) -> None:
    proof, context = await adapter(case)
    with pytest.raises(AuthorizationDenied, match="actor differs"):
        await selected(proof, case, replace(context, principal_id=uuid4()))
    assert snapshots(case) == 0 and not case.port.queries
