"""Probe bounded Temporal Schedule catch-up by restarting an explicit isolated server."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from temporalio import workflow
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleDescription,
    ScheduleHandle,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.worker import Worker


@workflow.defn(name="GridCrewS4CatchupProbeWorkflow")
class CatchupProbeWorkflow:
    @workflow.run
    async def run(self) -> str:
        return "completed"


def _compose_command(env_file: Path, project: str, *args: str) -> list[str]:
    root = Path(__file__).resolve().parents[1]
    return [
        "docker",
        "compose",
        "--env-file",
        str(env_file),
        "-p",
        project,
        "-f",
        str(root / "infra/compose/compose.yaml"),
        *args,
    ]


def _compose(env_file: Path, project: str, *args: str) -> str:
    result = subprocess.run(
        _compose_command(env_file, project, *args),
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return result.stdout


async def _wait_for_server(address: str) -> Client:
    last_error: Exception | None = None
    for _ in range(120):
        try:
            client = await Client.connect(address)
            await client.service_client.check_health()
            return client
        except Exception as error:
            last_error = error
            await asyncio.sleep(1)
    raise RuntimeError("isolated Temporal server did not become healthy") from last_error


async def _wait_for_actions(handle: ScheduleHandle, minimum: int) -> ScheduleDescription:
    for _ in range(100):
        description = await handle.describe()
        if description.info.num_actions >= minimum:
            return description
        await asyncio.sleep(0.1)
    raise AssertionError(f"Schedule did not reach {minimum} actions")


async def _probe(env_file: Path, project: str, address: str) -> None:
    client = await _wait_for_server(address)
    schedule_id = f"gc-s4-catchup-{uuid4().hex}"
    queue = f"gridcrew.s4.catchup.{uuid4().hex}"
    stopped = False
    async with Worker(client, task_queue=queue, workflows=[CatchupProbeWorkflow]):
        handle = await client.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    CatchupProbeWorkflow.run,
                    id=f"{schedule_id}-occurrence",
                    task_queue=queue,
                ),
                spec=ScheduleSpec(
                    intervals=[ScheduleIntervalSpec(every=timedelta(seconds=2))],
                    start_at=datetime.now(UTC) + timedelta(seconds=2),
                    time_zone_name="UTC",
                ),
                policy=SchedulePolicy(
                    overlap=ScheduleOverlapPolicy.SKIP,
                    catchup_window=timedelta(seconds=10),
                ),
                state=ScheduleState(paused=False),
            ),
        )
        try:
            before = await _wait_for_actions(handle, 2)
            assert before.schedule.policy.catchup_window == timedelta(seconds=10)
            stopped_at = datetime.now(UTC)
            await asyncio.to_thread(_compose, env_file, project, "stop", "temporal")
            stopped = True
            await asyncio.sleep(20)
            await asyncio.to_thread(_compose, env_file, project, "start", "temporal")
            stopped = False
            await _wait_for_server(address)
            recovered_at = datetime.now(UTC)
            after = await _wait_for_actions(handle, before.info.num_actions + 1)
            for _ in range(30):
                if (
                    after.info.num_actions_missed_catchup_window
                    > before.info.num_actions_missed_catchup_window
                ):
                    break
                await asyncio.sleep(1)
                after = await handle.describe()
            assert (
                after.info.num_actions_missed_catchup_window
                > before.info.num_actions_missed_catchup_window
            ), "missed actions outside the bounded catch-up window were not counted"
            assert after.info.num_actions > before.info.num_actions
            print(
                json.dumps(
                    {
                        "schedule_id": schedule_id,
                        "server_stopped_at": stopped_at.isoformat(),
                        "server_recovered_at": recovered_at.isoformat(),
                        "catchup_window_seconds": 10,
                        "actions_before": before.info.num_actions,
                        "actions_after": after.info.num_actions,
                        "missed_before": before.info.num_actions_missed_catchup_window,
                        "missed_after": after.info.num_actions_missed_catchup_window,
                    },
                    sort_keys=True,
                )
            )
        finally:
            if stopped:
                await asyncio.to_thread(_compose, env_file, project, "start", "temporal")
                await _wait_for_server(address)
            await handle.delete()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--expected-container", required=True)
    parser.add_argument("--temporal-address", required=True)
    args = parser.parse_args()
    if not args.env_file.is_file() or not re.fullmatch(r"gridcrew-[a-z0-9-]+", args.project):
        parser.error("an existing isolated gridcrew Compose project and env file are required")
    if args.expected_container != f"{args.project}-temporal-1":
        parser.error("expected container must exactly identify the isolated Temporal service")
    output = _compose(args.env_file, args.project, "ps", "--format", "json", "temporal")
    containers = [json.loads(line) for line in output.splitlines() if line.strip()]
    if (
        len(containers) != 1
        or containers[0].get("Name") != args.expected_container
        or containers[0].get("Project") != args.project
        or containers[0].get("Service") != "temporal"
    ):
        parser.error("the requested Compose project does not own exactly one matching server")
    if containers[0].get("State") != "running":
        parser.error("the isolated Temporal server is not running before the probe")
    asyncio.run(_probe(args.env_file, args.project, args.temporal_address))


if __name__ == "__main__":
    main()
