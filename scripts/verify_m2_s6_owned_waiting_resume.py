"""Resume five exact failed S6 fixtures through real OIDC commands, retaining all history."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from gridcrew_application import (  # noqa: E402
    AuthorizationService,
    OpenWorkflowExecution,
    TaskCommandService,
    TaskService,
    TemporalCommandDispatchService,
)
from gridcrew_config import Environment, Settings  # noqa: E402
from gridcrew_contracts import TaskWorkflowResult  # noqa: E402
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient  # noqa: E402
from gridcrew_object_store import S3ObjectStore, build_object_key  # noqa: E402
from gridcrew_persistence import (  # noqa: E402
    SqlApprovalActivityStore,
    SqlAuthorizationReader,
    SqlInputActivityStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskCompensationStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (  # noqa: E402
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_worker_artifact.activities import ArtifactActivities  # noqa: E402
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities  # noqa: E402
from gridcrew_worker_tool.input_activities import InputControlActivities  # noqa: E402
from gridcrew_worker_tool.task_activities import TaskControlActivities  # noqa: E402
from gridcrew_worker_tool.task_runs import TaskRunActivities  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from temporalio.client import Client  # noqa: E402
from temporalio.worker import Replayer, Worker  # noqa: E402

from scripts.verify_m2_s5_existing_project import (  # noqa: E402
    PROJECT,
    existing_project_environment,
)
from tests.integration.test_m2_approval_delivery import (  # noqa: E402
    _wait_for_input_request,
    _wait_for_round,
)
from tests.integration.test_m2_task_delivery import _real_oidc_subject  # noqa: E402

# Read-only identified on 2026-09-28; never discover mutation targets from a prefix.
TARGETS = (
    ("40f62430-77b2-4c6a-bf04-d855db8b30f0", "01a0e6f4-6f02-75af-a11f-6c57873e1fe0", 1, 2),
    ("67e7746a-eda2-46ea-a89f-446a80bd7bfe", "01a0e6f4-6f1d-710d-abc3-6f0f3c7539fe", 1, 1),
    ("ec0e67fb-367c-4a5e-95a0-a863d523cce5", "01a0e6f6-fd93-736f-bbef-be0a8c443c87", 1, 2),
    ("a500d9a9-1de5-47d9-a3a1-b3107a24b557", "01a0e6f6-fdaf-7c4b-951a-517af58b5724", 1, 1),
    ("c7de13de-2bd7-414a-97dc-c21b1e535f6f", "01a0e6fa-f3e5-7a4a-991d-adb696d44f43", 2, 9),
)


async def resume_owned_fixtures(environment: dict[str, str]) -> None:
    engine = create_async_engine(environment["GRIDCREW_TEST_APP_DATABASE_URL"])
    fixture_engine = create_async_engine(environment["GRIDCREW_TEST_DATABASE_URL"])
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(environment["GRIDCREW_TEST_APP_DATABASE_URL"]),
        s3_endpoint=environment["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(environment["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(environment["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s3-test",
    )
    client = await Client.connect(
        environment["GRIDCREW_TEST_TEMPORAL_ADDRESS"], data_converter=DATA_CONVERTER
    )
    storage = S3ObjectStore(settings)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    task_store = SqlTaskStore.from_engine(engine)
    tasks = TaskService(authorization, task_store, environment="test")
    command_store = SqlTaskCommandStore.from_engine(engine)
    commands = TaskCommandService(authorization, task_store, command_store)
    dispatch = TemporalCommandDispatchService(command_store, TemporalCommandClient(client))
    temporal = TemporalTaskClient(client)
    store = SqlTemporalDispatchStore.from_engine(engine)
    control_store = SqlTaskActivityStore.from_engine(engine)
    control = TaskControlActivities(control_store, SqlTaskCompensationStore.from_engine(engine))
    approvals = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine))
    inputs = InputControlActivities(SqlInputActivityStore.from_engine(engine))
    runs = TaskRunActivities(store, client)
    artifacts = ArtifactActivities(storage, settings.s3_bucket, control_store, environment="test")
    replayer = Replayer(
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        data_converter=DATA_CONVERTER,
    )
    try:
        async with AsyncExitStack() as stack:
            for worker in (
                Worker(
                    client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    build_id="gridcrew-m2-s6-owned-fixture-resume-v1",
                ),
                Worker(
                    client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        control.prepare_task,
                        control.record_result,
                        control.compensate_result,
                        control.mark_compensation_pending,
                        approvals.begin_approval,
                        approvals.decide_approval,
                        approvals.timeout_approval,
                        inputs.open_input,
                        inputs.accept_input,
                        inputs.timeout_input,
                        runs.register_continued_run,
                    ],
                ),
                Worker(
                    client,
                    task_queue=TASK_ARTIFACT_TASK_QUEUE,
                    activities=[
                        artifacts.inspect_task_artifact,
                        artifacts.stage_task_artifact,
                        artifacts.commit_approved_task,
                    ],
                ),
            ):
                await stack.enter_async_context(worker)
            for task_text, first_run_id, generation, approval_round in TARGETS:
                task_id = UUID(task_text)
                async with engine.connect() as connection:
                    row = (
                        await connection.execute(
                            text(
                                "SELECT t.tenant_id, t.requester_principal_id, t.workspace_id, "
                                "t.business_key, t.input_manifest, c.workflow_id, c.first_run_id, "
                                "c.current_run_id, c.current_generation, w.created_by "
                                "FROM tasks t JOIN workflow_execution_chains c "
                                "ON c.tenant_id=t.tenant_id AND c.task_id=t.id "
                                "JOIN workspaces w ON w.tenant_id=t.tenant_id "
                                "AND w.id=t.workspace_id "
                                "WHERE t.id=:task"
                            ),
                            {"task": task_id},
                        )
                    ).one()
                if (
                    row.first_run_id != first_run_id
                    or row.current_generation != generation
                    or not row.business_key.startswith(("s6-upgrade-", "s6-continue-"))
                    or row.workflow_id != f"gc-task-v1-{row.tenant_id.hex}-{task_id.hex}"
                ):
                    raise RuntimeError("owned fixture identity changed; refusing to resume")
                ids = {
                    "tenant": row.tenant_id,
                    "owner": row.requester_principal_id,
                    "system": row.created_by,
                    "workspace": row.workspace_id,
                    "approver": UUID(row.input_manifest["approver_principal_id"]),
                }
                owner = await _real_oidc_subject(fixture_engine, engine, settings, ids)
                approver = await _real_oidc_subject(
                    fixture_engine,
                    engine,
                    settings,
                    ids,
                    principal_key="approver",
                    username="local-admin",
                    credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
                )
                handle = client.get_workflow_handle(row.workflow_id, run_id=row.current_run_id)
                description = await handle.describe()
                if description.close_time is None:
                    state = await handle.query("state")
                    if state["phase"] == "waiting_input":
                        round_number = await _wait_for_input_request(commands, owner, task_id)
                        command_id = uuid5(NAMESPACE_URL, f"gridcrew/s6/resume/input/{task_id}")
                        await commands.submit_input_revision(
                            owner,
                            task_id=task_id,
                            round=round_number,
                            command_id=command_id,
                            review_context="Synthetic continuation after exporter correction",
                            reason="Resume the exact owned fixture, preserving the original Run",
                        )
                        await dispatch.run_once("s6-owned-input-resume")
                    elif state["phase"] != "waiting_approval":
                        raise RuntimeError("owned fixture is not in its expected live wait")
                    approval_id, _ = await _wait_for_round(engine, task_id, approval_round)
                    command_id = uuid5(NAMESPACE_URL, f"gridcrew/s6/resume/approval/{task_id}")
                    await commands.submit_approval_decision(
                        approver,
                        approval_id=approval_id,
                        round=approval_round,
                        command_id=command_id,
                        decision_kind="approved",
                        conditions=None,
                        reason="Approve the exact original fixture after correcting its test",
                    )
                    await dispatch.run_once("s6-owned-approval-resume")
                result = TaskWorkflowResult.model_validate(
                    await asyncio.wait_for(handle.result(), timeout=30)
                )
                assert result.task_id == task_id and result.run_id == row.current_run_id
                execution = OpenWorkflowExecution(
                    ids["tenant"], task_id, client.namespace, row.workflow_id, row.current_run_id
                )
                close = await temporal.describe_close(execution)
                assert close is not None and close.close_status == "completed"
                await store.record_worker_builds(
                    execution, await temporal.observe_worker_builds(execution)
                )
                await store.record_close(execution, close)
                detail = await tasks.get_task(owner, task_id)
                assert len(detail.deliverables) == 1
                key = build_object_key(
                    f"artifacts/task-{task_id.hex}/verification-result-v1.json",
                    environment="test",
                    tenant_id=str(ids["tenant"]),
                )
                body = await asyncio.to_thread(storage.get_bytes, key)
                assert hashlib.sha256(body).hexdigest() == result.output_checksum
                chain = await tasks.get_execution(owner, task_id)
                assert chain.first_run_id == first_run_id and chain.current_generation == generation
                for run in chain.runs:
                    await replayer.replay_workflow(
                        await client.get_workflow_handle(
                            row.workflow_id, run_id=run.run_id
                        ).fetch_history()
                    )
                for number in range(1, approval_round + 1):
                    await replayer.replay_workflow(
                        await client.get_workflow_handle(
                            f"gc-approval-v1-{ids['tenant'].hex}-{task_id.hex}-r{number}"
                        ).fetch_history()
                    )
                print(
                    f"Owned fixture resumed: task={task_id}, first_run={first_run_id}, "
                    f"generation={generation}"
                )
    finally:
        await engine.dispose()
        await fixture_engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, choices=[PROJECT])
    parser.add_argument(
        "--database-name", required=True, choices=["gridcrew_test_s4_regression_20260927"]
    )
    arguments = parser.parse_args()
    environment = existing_project_environment(arguments.project, arguments.database_name)
    os.environ.update(environment)  # fixture OIDC helper; never persisted or printed
    asyncio.run(resume_owned_fixtures(environment))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
