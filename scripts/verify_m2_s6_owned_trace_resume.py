"""Resume only two identified failed trace fixtures, never replace their original Runs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from gridcrew_api.runtime import InfrastructureRuntime  # noqa: E402
from gridcrew_application import (  # noqa: E402
    TemporalCommandDispatchService,
    TemporalDispatchService,
)
from gridcrew_config import Environment, Settings  # noqa: E402
from gridcrew_contracts import TaskWorkflowResult  # noqa: E402
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient  # noqa: E402
from gridcrew_object_store import S3ObjectStore  # noqa: E402
from gridcrew_persistence import SqlTaskCommandStore, SqlTemporalDispatchStore  # noqa: E402
from gridcrew_temporal_workflows import (  # noqa: E402
    DATA_CONVERTER,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from temporalio.client import Client  # noqa: E402
from temporalio.worker import Replayer  # noqa: E402

from scripts.verify_m2_s5_existing_project import (  # noqa: E402
    PROJECT,
    existing_project_environment,
)
from tests.integration.test_m2_approval_delivery import _wait_for_round  # noqa: E402
from tests.integration.test_m2_task_delivery import _real_oidc_subject  # noqa: E402
from tests.integration.test_m2_worker_health import ROLES, _ready, _start  # noqa: E402

# Exact read-only identified targets, not a prefix-based mutation discovery.
TARGETS = (
    (
        "gridcrew_test_s6_trace_f5bfe0652e75487193c99f60058b189b",
        "3c640d0b-07f6-4149-baed-56bdecd87a99",
        "01a0e7e9-24bb-7196-b6d3-95f902fdfeb4",
        "s6-trace-2ff943fef16d4f5d8fc516e5b5882060",
    ),
    (
        "gridcrew_test_s6_trace_c20337ff381a47e88b24d67ebd8edd7f",
        "f17ec8d6-88ab-4531-a900-6c03f8d112da",
        "01a0e7ea-6936-7b93-9825-fa411b35db17",
        "s6-trace-7ec1b18f02754705ac36678ec991a936",
    ),
)


async def resume(database: str, task_text: str, expected_run: str, namespace: str) -> None:
    environment = existing_project_environment(PROJECT, database)
    # Entry points get only their declared loopback runtime dependencies, as in
    # the existing native health gate. No unrelated bootstrap credentials.
    os.environ.update(environment)
    task_id = UUID(task_text)
    settings = Settings(
        env=Environment.TEST,
        service_name="gridcrew-s6-owned-trace-resume",
        database_url=SecretStr(environment["GRIDCREW_TEST_APP_DATABASE_URL"]),
        temporal_address=environment["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        temporal_namespace=namespace,
        s3_endpoint=environment["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(environment["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(environment["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s3-test",
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
    )
    runtime = InfrastructureRuntime(settings)
    fixture_engine = create_async_engine(environment["GRIDCREW_TEST_DATABASE_URL"])
    try:
        async with runtime.engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 1
            row = (
                await connection.execute(
                    text(
                        "SELECT t.tenant_id, t.requester_principal_id, t.workspace_id, "
                        "t.business_key, "
                        "t.input_manifest, c.namespace, c.workflow_id, c.first_run_id, "
                        "c.current_run_id, c.current_generation, w.created_by "
                        "FROM tasks t JOIN workflow_execution_chains c "
                        "ON c.tenant_id=t.tenant_id AND c.task_id=t.id "
                        "JOIN workspaces w ON w.tenant_id=t.tenant_id AND w.id=t.workspace_id "
                        "WHERE t.id=:task"
                    ),
                    {"task": task_id},
                )
            ).one()
        if (
            row.first_run_id != expected_run
            or row.current_run_id != expected_run
            or row.current_generation != 1
            or row.namespace != namespace
            or not row.business_key.startswith("s6-trace-")
            or row.workflow_id != f"gc-task-v1-{row.tenant_id.hex}-{task_id.hex}"
            or row.input_manifest.get("require_approval") is not True
        ):
            raise RuntimeError("Exact owned trace fixture identity changed; refusing mutation")
        ids = {
            "tenant": row.tenant_id,
            "owner": row.requester_principal_id,
            "system": row.created_by,
            "workspace": row.workspace_id,
            "approver": UUID(row.input_manifest["approver_principal_id"]),
        }
        owner = await _real_oidc_subject(fixture_engine, runtime.engine, settings, ids)
        approver = await _real_oidc_subject(
            fixture_engine,
            runtime.engine,
            settings,
            ids,
            principal_key="approver",
            username="local-admin",
            credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        )
        client = await Client.connect(
            settings.temporal_address,
            namespace=namespace,
            data_converter=DATA_CONVERTER,
            interceptors=[GridCrewTracingInterceptor(runtime.observability.tracer)],
        )
        handle = client.get_workflow_handle(
            row.workflow_id, run_id=expected_run, result_type=TaskWorkflowResult
        )
        updater = TemporalCommandDispatchService(
            SqlTaskCommandStore.from_engine(runtime.engine),
            TemporalCommandClient(client, tracer=runtime.observability.tracer),
        )
        starter = TemporalDispatchService(
            runtime.authorization,
            SqlTemporalDispatchStore.from_engine(runtime.engine),
            TemporalTaskClient(client, tracer=runtime.observability.tracer),
            environment="test",
        )
        async with AsyncExitStack() as stack:
            processes = []
            for role in ROLES:
                owned = await _start(role, namespace)
                processes.append(owned)
                stack.push_async_callback(owned.stop)
            await asyncio.gather(*(_ready(owned) for owned in processes))
            if (await handle.describe()).close_time is None:
                assert (await handle.query(DigitalEmployeeTaskWorkflow.state))[
                    "phase"
                ] == "waiting_approval"
                approval_id, _ = await _wait_for_round(runtime.engine, task_id, 1)
                await runtime.task_commands.submit_approval_decision(
                    approver,
                    approval_id=approval_id,
                    round=1,
                    command_id=uuid5(NAMESPACE_URL, f"gridcrew/s6/trace-resume/{task_id}"),
                    decision_kind="approved",
                    conditions=None,
                    reason="Approve the exact original trace fixture after correcting its test",
                )
                assert (await updater.run_once("s6-owned-trace-resume")).acknowledged == 1
            result = await asyncio.wait_for(handle.result(), 30)
            assert result.task_id == task_id and result.run_id == expected_run
            await starter.reconcile_closed()
            task = await runtime.tasks.get_task(owner, task_id)
            assert task.execution is not None and task.execution.state == "completed"
            assert task.execution.run_id == expected_run and len(task.deliverables) == 1
            assert task.deliverables[0].evidence_id == result.evidence_id
            async with runtime.engine.connect() as connection:
                key = (
                    await connection.execute(
                        text(
                            "SELECT object_key FROM artifact_versions WHERE tenant_id=:tenant "
                            "AND artifact_id=:artifact AND version=1"
                        ),
                        {"tenant": ids["tenant"], "artifact": result.output_artifact_id},
                    )
                ).scalar_one()
                child = (
                    await connection.execute(
                        text(
                            "SELECT child_workflow_id, child_run_id FROM approval_rounds "
                            "WHERE tenant_id=:tenant AND approval_id IN "
                            "(SELECT id FROM approvals WHERE tenant_id=:tenant AND task_id=:task)"
                        ),
                        {"tenant": ids["tenant"], "task": task_id},
                    )
                ).one()
            content = await asyncio.to_thread(S3ObjectStore(settings).get_bytes, key)
            assert hashlib.sha256(content).hexdigest() == result.output_checksum
            replay = Replayer(
                workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                data_converter=DATA_CONVERTER,
            )
            await replay.replay_workflow(await handle.fetch_history())
            await replay.replay_workflow(
                await client.get_workflow_handle(
                    child.child_workflow_id, run_id=child.child_run_id
                ).fetch_history()
            )
            await asyncio.gather(*(owned.stop() for owned in processes))
            assert all(owned.process.returncode == 0 for owned in processes)
            print(
                "S6_OWNED_TRACE_RESUMED "
                + json.dumps(
                    {
                        "database": database,
                        "namespace": namespace,
                        "task_id": str(task_id),
                        "run_id": expected_run,
                        "state": "completed",
                        "original_run_preserved": True,
                        "output_checksum": result.output_checksum,
                        "worker_exit_codes": [0, 0, 0],
                    }
                )
            )
    finally:
        await fixture_engine.dispose()
        await runtime.close()


async def main() -> None:
    for target in TARGETS:
        await resume(*target)


if __name__ == "__main__":
    asyncio.run(main())
