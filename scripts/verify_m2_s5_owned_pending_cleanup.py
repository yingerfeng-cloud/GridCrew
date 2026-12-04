"""Finish exactly four failed S5 fixtures through authorized live recovery, not SQL state edits."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from gridcrew_application import (  # noqa: E402
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    OpenWorkflowExecution,
    TaskCommandService,
    TemporalCommandDispatchService,
)
from gridcrew_config import Environment, Settings  # noqa: E402
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient  # noqa: E402
from gridcrew_domain import ActorType  # noqa: E402
from gridcrew_object_store import S3ObjectStore  # noqa: E402
from gridcrew_persistence import (  # noqa: E402
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskCompensationStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import (  # noqa: E402
    DATA_CONVERTER,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_worker_tool.task_activities import TaskControlActivities  # noqa: E402
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from temporalio.client import Client, WorkflowFailureError  # noqa: E402
from temporalio.exceptions import CancelledError  # noqa: E402
from temporalio.worker import Replayer, Worker  # noqa: E402

from scripts.verify_m2_s5_existing_project import (  # noqa: E402
    PROJECT,
    existing_project_environment,
)
from tests.integration.test_m1_role_matrix import seed_baseline_role  # noqa: E402

# Exact failed runs identified read-only on 2026-09-28; no discovery-based mutations.
TARGETS = (
    ("79413b94-42a3-49d2-84c5-fea3f13f61bf", "01a0e5ea-3f61-799f-9f5e-8f88d1251c97"),
    ("25a4656f-b6d3-4567-a72b-11a2bd53fc50", "01a0e5eb-3122-7e31-9c62-4ba53fabaa5c"),
    ("078fe14f-9c94-4b5c-81dd-1c84eadeae77", "01a0e5ec-22b9-78ec-84f5-91bcd35da85f"),
    ("b41cc8de-aad8-494b-8abe-9d89c779b10a", "01a0e5ec-9b3b-71d5-92f7-5a050450e132"),
)


async def finish_owned_fixtures(environment: dict[str, str]) -> None:
    engine = create_async_engine(environment["GRIDCREW_TEST_APP_DATABASE_URL"])
    fixture_engine = create_async_engine(environment["GRIDCREW_TEST_DATABASE_URL"])
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(environment["GRIDCREW_TEST_APP_DATABASE_URL"]),
        s3_endpoint=environment["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(environment["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(environment["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s5-test",
        temporal_address=environment["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
    )
    client = await Client.connect(settings.temporal_address, data_converter=DATA_CONVERTER)
    storage = S3ObjectStore(settings)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    commands = SqlTaskCommandStore.from_engine(engine)
    command_service = TaskCommandService(authorization, SqlTaskStore.from_engine(engine), commands)
    lifecycle_store = SqlTaskLifecycleStore.from_engine(engine)
    lifecycle = TaskLifecycleActivities(lifecycle_store, client)
    control = TaskControlActivities(
        SqlTaskActivityStore.from_engine(engine), SqlTaskCompensationStore.from_engine(engine)
    )
    dispatcher = TemporalCommandDispatchService(
        commands, TemporalCommandClient(client, lifecycle_store)
    )
    try:
        async with AsyncExitStack() as stack:
            for worker in (
                Worker(
                    client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow],
                ),
                Worker(
                    client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[
                        control.compensate_result,
                        control.mark_compensation_pending,
                        lifecycle.accept_recovery,
                        lifecycle.complete_recovery,
                    ],
                ),
            ):
                await stack.enter_async_context(worker)
            for task_id_text, run_id in TARGETS:
                task_id = UUID(task_id_text)
                async with engine.connect() as connection:
                    row = (
                        await connection.execute(
                            text(
                                "SELECT c.tenant_id, c.workflow_id, c.current_run_id, "
                                "c.workflow_type, t.requester_principal_id, t.workspace_id, "
                                "t.business_key, p.chain_sequence, "
                                "r.close_status, r.started_at, v.object_key, v.checksum "
                                "FROM tasks t JOIN workflow_execution_chains c "
                                "ON c.tenant_id=t.tenant_id AND c.task_id=t.id "
                                "JOIN workflow_execution_runs r ON r.tenant_id=t.tenant_id "
                                "AND r.task_id=t.id "
                                "AND r.run_id=:run JOIN execution_projections p "
                                "ON p.tenant_id=t.tenant_id AND p.task_id=t.id "
                                "JOIN task_deliverables d ON d.tenant_id=t.tenant_id "
                                "AND d.task_id=t.id "
                                "JOIN artifact_versions v ON v.tenant_id=d.tenant_id "
                                "AND v.artifact_id=d.artifact_id AND v.version=d.artifact_version "
                                "WHERE t.id=:task"
                            ),
                            {"task": task_id, "run": run_id},
                        )
                    ).one()
                if (
                    row.current_run_id != run_id
                    or not row.business_key.startswith("s5-cancel-")
                    or row.workflow_type != "DigitalEmployeeTaskWorkflow"
                    or row.workflow_id != f"gc-task-v1-{row.tenant_id.hex}-{task_id.hex}"
                ):
                    raise RuntimeError("cleanup target does not match owned failed fixture")
                handle = client.get_workflow_handle(row.workflow_id, run_id=run_id)
                description = await handle.describe()
                if description.run_id != run_id:
                    raise RuntimeError("cleanup exact Temporal Run mismatch")
                original = await asyncio.to_thread(storage.get_bytes, row.object_key)
                if hashlib.sha256(original).hexdigest() != row.checksum:
                    raise RuntimeError("owned delivery checksum changed")
                if description.close_time is None:
                    state = await handle.query("state")
                    if state["phase"] != "compensation_pending":
                        raise RuntimeError("owned Workflow is not awaiting controlled compensation")
                    async with fixture_engine.begin() as connection:
                        system_id = (
                            await connection.execute(
                                text(
                                    "SELECT w.created_by FROM workspaces w JOIN principals p "
                                    "ON p.id=w.created_by WHERE w.tenant_id=:tenant "
                                    "AND w.id=:workspace AND p.actor_type=:actor"
                                ),
                                {
                                    "tenant": row.tenant_id,
                                    "workspace": row.workspace_id,
                                    "actor": "system",
                                },
                            )
                        ).scalar_one()
                        # A fixture operator grant in this exact isolated workspace;
                        # never a production principal/permission bypass or state change.
                        await seed_baseline_role(
                            connection,
                            tenant_id=row.tenant_id,
                            system_id=system_id,
                            principal_id=row.requester_principal_id,
                            role_key="tenant_admin",
                            scope_type="workspace",
                            workspace_id=row.workspace_id,
                        )
                    subject = AuthorizationSubject(
                        principal_id=row.requester_principal_id,
                        tenant_id=row.tenant_id,
                        actor_type=ActorType.HUMAN,
                        authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                        source_fingerprint="owned-s5-fixture-cleanup",
                        correlation_id=f"cleanup-{task_id}",
                        trace_id="c" * 32,
                    )
                    command_id = uuid5(NAMESPACE_URL, f"gridcrew/s5/owned-failed-cleanup/{task_id}")
                    await command_service.resume_compensation(
                        subject,
                        task_id=task_id,
                        command_id=command_id,
                        expected_projection_version=row.chain_sequence,
                        reason=(
                            "Retry fixed compensation after correcting failed test Worker; "
                            "exact owned fixture"
                        ),
                    )
                    await dispatcher.run_once(f"owned-cleanup-{task_id}")
                    receipt = await commands.get_receipt(row.tenant_id, task_id, command_id)
                    if receipt is None or receipt.result_code != "compensation_resumed":
                        raise RuntimeError("owned cleanup did not obtain verified recovery receipt")
                    try:
                        await asyncio.wait_for(handle.result(), timeout=30)
                    except WorkflowFailureError as error:
                        if not isinstance(error.cause, CancelledError):
                            raise
                    else:
                        raise RuntimeError("owned cancellation did not close as cancelled")
                execution = OpenWorkflowExecution(
                    tenant_id=row.tenant_id,
                    task_id=task_id,
                    namespace="default",
                    workflow_id=row.workflow_id,
                    run_id=run_id,
                )
                close = await TemporalTaskClient(client).describe_close(execution)
                if close is None or close.close_status != "cancelled":
                    raise RuntimeError("owned cleanup has no native cancelled close proof")
                await SqlTemporalDispatchStore.from_engine(engine).record_close(execution, close)
                await Replayer(
                    workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
                ).replay_workflow(await handle.fetch_history())
                if await asyncio.to_thread(storage.get_bytes, row.object_key) != original:
                    raise RuntimeError("owned cleanup changed immutable delivery bytes")
                print(f"Verified owned fixture recovery and Canceled History: {task_id} / {run_id}")
    finally:
        await engine.dispose()
        await fixture_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, choices=[PROJECT])
    parser.add_argument(
        "--database-name", required=True, choices=["gridcrew_test_s4_regression_20260927"]
    )
    args = parser.parse_args()
    asyncio.run(
        finish_owned_fixtures(existing_project_environment(args.project, args.database_name))
    )


if __name__ == "__main__":
    main()
