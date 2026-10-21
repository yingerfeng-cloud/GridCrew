"""Actual control stores/services/SDK client on declared SQL/IAM/protobuf ports."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.policy import policy_checksum
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.schedules import ScheduleService
from gridcrew_contracts.formal_schedules import ReviseFormalScheduleRequest
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)
from gridcrew_persistence.formal_schedule_controls import SqlFormalScheduleControls
from gridcrew_persistence.models import Principal, ScheduleBinding, TemporalDispatchRecord
from gridcrew_persistence.schedules import SqlScheduleControlStore, SqlScheduleStore
from gridcrew_persistence.tasks import SqlTaskStore
from sqlalchemy import update
from temporalio.client import Client

from tests.fixtures.m3_formal_schedules import FormalScheduleFixture
from tests.fixtures.m3_schedule_sdk import ScheduleSdkPort


class ControlFixture(FormalScheduleFixture):
    def __init__(self, monkeypatch: Any) -> None:
        super().__init__(monkeypatch)
        original = self.iam.load

        async def load(**args: Any) -> Any:
            snapshot = await original(**args)
            if snapshot is None:
                return None
            actions = tuple(
                a
                for a in (
                    *snapshot.grants[0].actions,
                    "schedule:enable",
                    "schedule:trigger",
                    "schedule:backfill",
                )
                if a not in self.denied_actions
                and a not in self.denied_by_actor.get(args["principal_id"], set())
            )
            return replace(
                snapshot,
                grants=tuple(
                    replace(
                        g,
                        actions=actions,
                        checksum=policy_checksum(
                            effect=g.effect, actions=actions, conditions=g.conditions
                        ),
                    )
                    for g in snapshot.grants
                ),
            )

        monkeypatch.setattr(self.iam, "load", load)
        self.control = SqlScheduleControlStore(self.sessions)
        self.scope = SqlFormalScheduleControls(
            self.sessions,
            self.iam.authorization,
            self.execution,
            cast(RuntimePolicyService, self),
            self.humans,
        )
        self.sdk = ScheduleSdkPort()
        client = TemporalScheduleClient(cast(Client, self.sdk))
        self.creates = ScheduleCreateDispatchService(
            self.iam.authorization,
            self.control,
            client,
            batch_size=10,
            lease_duration=timedelta(seconds=30),
            formal=self.scope,
        )
        self.states = ScheduleStateDispatchService(
            self.iam.authorization,
            self.control,
            SqlScheduleStore(self.sessions),
            SqlTaskStore(self.sessions),
            client,
            environment="test",
            batch_size=10,
            lease_duration=timedelta(seconds=30),
            formal=self.scope,
        )
        self.management = ScheduleService(
            self.iam.authorization,
            SqlScheduleStore(self.sessions),
            SqlTaskStore(self.sessions),
            environment="test",
            formal=self.scope,
        )

    def make_available(self, command_id: Any) -> None:
        with self.sql.engine.begin() as db:
            db.execute(
                update(TemporalDispatchRecord)
                .where(TemporalDispatchRecord.command_id == command_id)
                .values(available_at=datetime.now(UTC) - timedelta(seconds=10))
            )


async def test_default_control_path_creates_paused_formal_input_and_controls_its_native_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-create")
    result = await f.creates.run_once("software-create-worker")
    assert result.claimed == result.acknowledged == 1
    assert f.sdk.mutations == ["create"]
    record = await f.management.get_schedule(f.subject, receipt.document.schedule_id)
    assert record.status == "paused"
    enabled = await f.management.request_state_control(
        f.subject,
        record.id,
        operation="enable",
        expected_version=1,
        reason="合成明确启用",
        idempotency_key="control-enable",
    )
    result = await f.states.run_once("software-state-worker")
    assert result.acknowledged == 1 and f.sdk.mutations == ["create", "enable"]
    current = await f.management.get_schedule(f.subject, record.id)
    assert current.status == "enabled" and current.version == 2
    assert (
        await f.management.get_control_receipt(f.subject, record.id, enabled.command_id)
    ).status == "acknowledged"


async def test_lost_create_ack_is_observed_without_another_send_after_permission_withdrawal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-create-loss")
    f.sdk.lose_create_ack = True
    assert (await f.creates.run_once("software-create-worker")).outcome_unknown == 1
    f.denied_by_actor[f.scheduler] = {"task:create"}
    f.denied_by_actor[f.subject.principal_id] = {"schedule:manage"}
    f.make_available(receipt.control.command_id)
    assert (await f.creates.run_once("software-create-worker")).acknowledged == 1
    assert f.sdk.mutations == ["create"]


async def test_revision_ack_loss_switches_pointer_once_and_preserves_old_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    initial = await f.schedule_request()
    receipt = await f.schedules.create(f.subject, initial, "control-revision-create")
    assert (await f.creates.run_once("software-create-worker")).acknowledged == 1
    change = await f.activation_request(spaces=(f.spaces[0],), left=False)
    await f.governance.change(
        f.subject, f.employee, "rollout", change, expected_version=2, key="control-gray"
    )
    task = await f.formal_request(key=initial.task.business_key)
    proposed = await f.schedules.revise(
        f.subject,
        receipt.document.schedule_id,
        ReviseFormalScheduleRequest(expected_version=1, spec=initial.spec, task=task),
        "control-revision",
    )
    f.sdk.lose_update_ack = True
    assert (await f.states.run_once("software-state-worker")).outcome_unknown == 1
    async with f.sessions() as session:
        binding = await session.get(ScheduleBinding, receipt.document.schedule_id)
        assert binding is not None and binding.current_revision == 1
        assert binding.employee_release_id == initial.task.employee_release_id
    f.denied_by_actor[f.subject.principal_id] = {"schedule:manage"}
    f.denied_by_actor[f.scheduler] = {"task:create"}
    f.make_available(proposed.control.command_id)
    assert (await f.states.run_once("software-state-worker")).acknowledged == 1
    async with f.sessions() as session:
        binding = await session.get(ScheduleBinding, receipt.document.schedule_id)
        assert binding is not None and binding.current_revision == 2 and binding.version == 2
        assert binding.employee_release_id == task.employee_release_id
    assert f.sdk.mutations == ["create", "revise"]
    original = await SqlScheduleStore(f.sessions).get_revision_template(
        f.subject.tenant_id, receipt.document.schedule_id, 1
    )
    assert original is not None and original.artifact_id == initial.task.goal_input.artifact_id


async def test_unknown_without_observed_effect_retains_unknown_and_sends_nothing_after_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-no-native")
    with f.sql.engine.begin() as db:
        db.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.command_id == receipt.control.command_id)
            .values(status="outcome_unknown")
        )
    f.denied_by_actor[f.scheduler] = {"task:create"}
    assert (await f.creates.run_once("software-create-worker")).outcome_unknown == 1
    assert f.sdk.mutations == []


@pytest.mark.parametrize("already_sent", [False, True])
async def test_expiry_blocks_first_send_but_observes_an_existing_native_effect(
    monkeypatch: pytest.MonkeyPatch, already_sent: bool
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-expiry")
    if already_sent:
        f.sdk.lose_create_ack = True
        assert (await f.creates.run_once("expiry-worker")).outcome_unknown == 1
    with f.sql.engine.begin() as db:
        db.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.command_id == receipt.control.command_id)
            .values(
                available_at=datetime.now(UTC) - timedelta(seconds=10),
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    result = await f.creates.run_once("expiry-worker")
    if already_sent:
        assert result.acknowledged == 1 and f.sdk.mutations == ["create"]
    else:
        assert result.rejected == 1 and f.sdk.mutations == []


async def test_physically_disabled_service_blocks_positive_control_but_allows_stop_and_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-stop")
    assert (await f.creates.run_once("stop-worker")).acknowledged == 1
    await f.management.request_state_control(
        f.subject,
        receipt.document.schedule_id,
        operation="enable",
        expected_version=1,
        reason="合成启用",
        idempotency_key="control-stop-enable",
    )
    assert (await f.states.run_once("stop-worker")).acknowledged == 1
    await f.management.request_trigger(
        f.subject,
        receipt.document.schedule_id,
        expected_version=2,
        reason="合成发送前撤回服务",
        idempotency_key="control-stop-trigger",
    )
    with f.sql.engine.begin() as db:
        db.execute(update(Principal).where(Principal.id == f.scheduler).values(status="inactive"))
    assert (await f.states.run_once("stop-worker")).rejected == 1
    # Negative controls remain available to the authorized manager after service disablement.
    for operation, version in (("pause", 2), ("delete", 3)):
        await f.management.request_state_control(
            f.subject,
            receipt.document.schedule_id,
            operation=operation,
            expected_version=version,
            reason="合成停用后收口",
            idempotency_key="control-stop-" + operation,
        )
        assert (await f.states.run_once("stop-worker")).acknowledged == 1
    assert f.sdk.mutations == ["create", "enable", "pause", "delete"]


async def test_an_owned_schedule_with_drifted_native_queue_is_quarantined_without_resend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    receipt = await f.schedules.create(f.subject, await f.schedule_request(), "control-drift")
    f.sdk.lose_create_ack = True
    assert (await f.creates.run_once("drift-worker")).outcome_unknown == 1
    identity = next(iter(f.sdk.values))
    f.sdk.values[identity].schedule.action.start_workflow.task_queue.name = "foreign-queue"
    f.make_available(receipt.control.command_id)
    assert (await f.creates.run_once("drift-worker")).quarantined == 1
    assert f.sdk.mutations == ["create"]


async def test_original_receipt_rechecks_actual_schedule_status_in_conditional_policies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ControlFixture(monkeypatch)
    await f.activate()
    request = await f.schedule_request()
    original = await f.schedules.create(f.subject, request, "control-status-policy")
    assert (await f.creates.run_once("policy-worker")).acknowledged == 1
    load = f.iam.load

    async def conditional(**args: Any) -> Any:
        snapshot = await load(**args)
        if snapshot is None or args["principal_id"] != f.subject.principal_id:
            return snapshot
        grants = []
        for g in snapshot.grants:
            for actions, conditions in (
                (tuple(a for a in g.actions if not a.startswith("schedule:")), g.conditions),
                (
                    tuple(a for a in g.actions if a.startswith("schedule:")),
                    {"resource_status": ["paused"]},
                ),
            ):
                grants.append(
                    replace(
                        g,
                        actions=actions,
                        conditions=conditions,
                        checksum=policy_checksum(
                            effect=g.effect, actions=actions, conditions=conditions
                        ),
                    )
                )
        return replace(snapshot, grants=tuple(grants))

    monkeypatch.setattr(f.iam, "load", conditional)
    past = await f.schedules.create(f.subject, request, "control-status-policy")
    assert past.document == original.document and f.sdk.mutations == ["create"]
    await f.management.request_state_control(
        f.subject,
        original.document.schedule_id,
        operation="enable",
        expected_version=1,
        reason="合成改变当前状态",
        idempotency_key="control-status-policy-enable",
    )
    assert (await f.states.run_once("policy-worker")).acknowledged == 1
    with pytest.raises(AuthorizationDenied):
        await f.schedules.create(f.subject, request, "control-status-policy")
    assert f.sdk.mutations == ["create", "enable"]
