"""Actual native patch receipts; SQL/IAM inputs use explicitly declared software ports."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_persistence.models import ScheduleOccurrence, TemporalDispatchRecord
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from sqlalchemy import func, select, update
from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
from temporalio.client import ScheduleActionExecutionStartWorkflow
from temporalio.testing import WorkflowEnvironment

from tests.test_m3_formal_schedule_controls import ControlFixture
from tests.test_m3_formal_schedule_local_temporal import native_paths

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("rotate", [False, True], ids=["direct", "continued"])
async def test_real_original_patch_receipts_survive_ack_loss_withdrawal_and_zero_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rotate: bool
) -> None:
    binary, evidence_root = native_paths(tmp_path)
    evidence = evidence_root / ("continued" if rotate else "direct")
    evidence.mkdir()
    f = ControlFixture(monkeypatch)
    await f.activate()
    schedule_request = await f.schedule_request()
    created = await f.schedules.create(f.subject, schedule_request, "native-receipt-create")
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=binary,
        ip="127.0.0.1",
        ui=False,
        runtime=safe_temporal_runtime(),
        dev_server_log_format="json",
        dev_server_log_level="warn",
        dev_server_extra_args=(
            ["--dynamic-config-value", "limit.historyCount.suggestContinueAsNew=18"]
            if rotate
            else []
        ),
    ) as env:
        server = await env.client.workflow_service.get_system_info(GetSystemInfoRequest())
        assert server.server_version == "1.31.2"
        native = TemporalScheduleClient(env.client)
        f.creates._client = f.states._client = native
        assert (await f.creates.run_once("native-receipt-worker")).acknowledged == 1
        binding = await f.management.get_schedule(f.subject, created.document.schedule_id)
        handle = env.client.get_schedule_handle(binding.temporal_schedule_id)
        workflow_id = "temporal-sys-scheduler:" + binding.temporal_schedule_id
        system = env.client.get_workflow_handle(workflow_id)
        mutations: list[str] = []
        original_trigger, original_backfill = native.trigger, native.backfill

        async def lose_trigger_reply(**args: Any) -> None:
            mutations.append("trigger")
            await original_trigger(**args)
            raise TimeoutError(
                "Injected original trigger acknowledgement loss after server acceptance"
            )

        async def lose_backfill_reply(**args: Any) -> None:
            mutations.append("backfill")
            await original_backfill(**args)
            raise TimeoutError(
                "Injected original backfill acknowledgement loss after server acceptance"
            )

        monkeypatch.setattr(native, "trigger", lose_trigger_reply)
        monkeypatch.setattr(native, "backfill", lose_backfill_reply)
        records: list[dict[str, object]] = []
        try:
            root_run = (await system.describe()).run_id
            trigger = await f.management.request_trigger(
                f.subject,
                binding.id,
                expected_version=1,
                reason="合成真实触发回执丢失",
                idempotency_key="native-receipt-trigger",
            )
            assert (await f.states.run_once("native-receipt-worker")).outcome_unknown == 1
            async with asyncio.timeout(20):
                while True:
                    if (await handle.describe()).info.num_actions == 1:
                        break
                    await asyncio.sleep(0.1)
            if rotate:
                # Exercise only public Schedule APIs on this owned paused fixture.
                # The isolated server's lower suggestion threshold causes native CAN.
                for index in range(8):
                    await handle.pause(note=f"Owned native receipt rotation {index}")
                    await asyncio.sleep(0.1)
                async with asyncio.timeout(20):
                    while True:
                        if (await system.describe()).run_id != root_run:
                            break
                        await asyncio.sleep(0.1)
            for operation, receipt in (("trigger", trigger), ("backfill", None)):
                if receipt is None:
                    f.denied_by_actor[f.subject.principal_id] = set()
                    f.denied_by_actor[f.scheduler] = set()
                    now = datetime.now(UTC).replace(microsecond=0)
                    receipt = await f.management.request_backfill(
                        f.subject,
                        binding.id,
                        expected_version=1,
                        start_at=now - timedelta(minutes=9),
                        end_at=now - timedelta(seconds=1),
                        reason="合成真实重叠补跑回执丢失",
                        idempotency_key="native-receipt-backfill",
                    )
                    assert (await f.states.run_once("native-receipt-worker")).outcome_unknown == 1
                    async with asyncio.timeout(20):
                        while True:
                            if (await handle.describe()).info.num_actions_skipped_overlap > 0:
                                break
                            await asyncio.sleep(0.1)
                    assert (await handle.describe()).info.num_actions == 1
                f.denied_by_actor[f.subject.principal_id] = {"schedule:" + operation}
                f.denied_by_actor[f.scheduler] = {"task:create"}
                with f.sql.engine.begin() as db:
                    db.execute(
                        update(TemporalDispatchRecord)
                        .where(TemporalDispatchRecord.command_id == receipt.command_id)
                        .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
                    )
                f.make_available(receipt.command_id)
                result = await f.states.run_once("native-receipt-worker")
                assert result.acknowledged == 1, result
                assert (
                    mutations == ["trigger"]
                    if operation == "trigger"
                    else mutations == ["trigger", "backfill"]
                )
                actual = await f.management.get_control_receipt(
                    f.subject, binding.id, receipt.command_id
                )
                assert actual.status == "acknowledged"
                async with f.sessions() as session:
                    original_command = await session.scalar(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.command_id == receipt.command_id
                        )
                    )
                    assert original_command is not None
                    original_payload = original_command.payload
                    original_hash = original_command.payload_hash
                records.append(
                    {
                        "operation": operation,
                        "command_id": str(receipt.command_id),
                        "status": actual.status,
                        "original_payload": original_payload,
                        "original_payload_sha256": original_hash,
                        "spec": schedule_request.spec.model_dump(mode="json"),
                    }
                )
            async with f.sessions() as session:
                assert (
                    await session.scalar(select(func.count()).select_from(ScheduleOccurrence)) == 0
                )
            native_info = (await handle.describe()).info
            run_id = (await system.describe()).run_id
            histories = []
            for index in range(8):
                history = await env.client.get_workflow_handle(
                    workflow_id, run_id=run_id
                ).fetch_history()
                filename = f"native-system-{index}.json"
                (evidence / filename).write_text(history.to_json())
                histories.append(
                    {"file": filename, "run_id": run_id, "events": len(history.events)}
                )
                run_id = history.events[
                    0
                ].workflow_execution_started_event_attributes.continued_execution_run_id
                if not run_id:
                    break
            assert len(histories) >= 2 if rotate else len(histories) == 1
            (evidence / "native-results.json").write_text(
                json.dumps(
                    {
                        "server_version": server.server_version,
                        "namespace": env.client.namespace,
                        "temporal_schedule_id": binding.temporal_schedule_id,
                        "commands": records,
                        "native_occurrence_actions": native_info.num_actions,
                        "native_overlap_skips": native_info.num_actions_skipped_overlap,
                        "original_mutation_attempts": mutations,
                        "histories": histories,
                        "database_iam_publication": "software ports",
                        "task_model_postgresql_docker_browser_preview": "not exercised",
                    },
                    indent=2,
                )
                + "\n"
            )
        finally:
            # There are no business workers: terminate only our owned pending native wrappers.
            for action in (await handle.describe()).info.recent_actions:
                assert isinstance(action.action, ScheduleActionExecutionStartWorkflow)
                await env.client.get_workflow_handle(
                    action.action.workflow_id,
                    run_id=action.action.first_execution_run_id,
                ).terminate("Owned native receipt fixture cleanup; no Task execution")
            await handle.delete()
