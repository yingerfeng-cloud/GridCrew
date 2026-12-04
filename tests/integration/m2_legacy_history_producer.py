"""Reproduce three real legacy paths from exact S4 source in an owned new stack."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import sys
import tarfile
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_application import (
    AuthorizationService,
    OpenWorkflowExecution,
    TaskCommandService,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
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
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.worker import Worker

from scripts.m2_verification_scope import VERIFICATION_PROJECT
from tests.integration.m2_execution_observation import owned_empty_observation_database
from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_approval_delivery import _wait_for_round
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _real_oidc_subject,
    _seed_task_source,
)
from tests.integration.test_m2_worker_upgrade import _git, _read_ready

BASELINE = "109483418c92474df6153ac6e4c3c0f4134aaed6"
BUILD = "gridcrew-m2-s4-1094834"


async def reproduce_legacy_histories(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    project = os.environ.get("GRIDCREW_M2_VERIFICATION_PROJECT", "")
    if not VERIFICATION_PROJECT.fullmatch(project):
        raise RuntimeError("legacy reproduction requires an owned S7 source")
    database, migration_url, application_url = await owned_empty_observation_database(
        "gridcrew_test_s7_legacy"
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration = create_async_engine(migration_url)
    engine = create_async_engine(application_url)
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s3-test",
    )
    process = None
    try:
        ids, checksum = await _seed_task_source(migration)
        ids["approver"] = uuid4()
        async with migration.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:approver,'human','active','Legacy approver',1)"
                ),
                ids,
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id,tenant_id,principal_id,status,version,created_by,updated_by) "
                    "VALUES (:id,:tenant,:approver,'active',1,:system,:system)"
                ),
                {**ids, "id": uuid4()},
            )
            await seed_baseline_role(
                connection,
                tenant_id=ids["tenant"],
                system_id=ids["system"],
                principal_id=ids["owner"],
                role_key="tenant_admin",
                scope_type="workspace",
                workspace_id=ids["workspace"],
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id,tenant_id,principal_id,role_id,scope_type,organization_id,"
                    "workspace_id,status,version,created_by,updated_by) "
                    "SELECT :id,:tenant,:approver,r.id,'workspace',NULL,:workspace,"
                    "'active',1,:system,:system FROM access_roles r "
                    "WHERE r.tenant_id=:tenant AND r.business_key='tenant_admin'"
                ),
                {**ids, "id": uuid4()},
            )
        storage = S3ObjectStore(settings)
        await asyncio.to_thread(storage.ensure_bucket)
        await asyncio.to_thread(
            storage.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        owner = await _real_oidc_subject(migration, engine, settings, ids)
        approver = await _real_oidc_subject(
            migration,
            engine,
            settings,
            ids,
            principal_key="approver",
            username="local-admin",
            credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        )
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
        )
        tasks = TaskService(authorization, SqlTaskStore.from_engine(engine), environment="test")
        address = os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"]
        namespace = "s7-legacy-" + uuid4().hex
        admin = await Client.connect(address, data_converter=DATA_CONVERTER)
        await admin.workflow_service.register_namespace(
            RegisterNamespaceRequest(
                namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
            )
        )
        client = await Client.connect(address, namespace=namespace, data_converter=DATA_CONVERTER)
        temporal = TemporalTaskClient(client)
        dispatch_store = SqlTemporalDispatchStore.from_engine(engine)
        starter = TemporalDispatchService(
            authorization, dispatch_store, temporal, environment="test"
        )
        command_store = SqlTaskCommandStore.from_engine(engine)
        commands = TaskCommandService(
            authorization, SqlTaskStore.from_engine(engine), command_store
        )
        updater = TemporalCommandDispatchService(command_store, TemporalCommandClient(client))
        control_store = SqlTaskActivityStore.from_engine(engine)
        control = TaskControlActivities(control_store, SqlTaskCompensationStore.from_engine(engine))
        approvals = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine))
        inputs = InputControlActivities(SqlInputActivityStore.from_engine(engine))
        artifacts = ArtifactActivities(
            storage, settings.s3_bucket, control_store, environment="test"
        )
        await _git("merge-base", "--is-ancestor", BASELINE, "HEAD")
        archive = await _git(
            "archive",
            "--format=tar",
            BASELINE,
            "packages/py/contracts",
            "packages/py/domain",
            "packages/py/temporal_workflows",
        )
        records: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="gridcrew-s7-legacy-source-") as temporary:
            source_root = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive)) as old:
                old.extractall(source_root, filter="data")
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "tests/integration/m2_compatible_worker_process.py"),
                "--source-root",
                str(source_root),
                "--source-commit",
                BASELINE,
                "--address",
                address,
                "--namespace",
                namespace,
                "--build",
                BUILD,
                cwd=ROOT,
                env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            ready = await _read_ready(process)
            assert ready["commit"] == BASELINE and ready["build_id"] == BUILD
            assert (
                ready["task_source_sha256"]
                == hashlib.sha256(
                    await _git(
                        "show",
                        BASELINE
                        + ":packages/py/temporal_workflows/src/gridcrew_temporal_workflows/task.py",
                    )
                ).hexdigest()
            )
            assert (
                ready["contracts_source_sha256"]
                == hashlib.sha256(
                    await _git(
                        "show",
                        BASELINE + ":packages/py/contracts/src/gridcrew_contracts/__init__.py",
                    )
                ).hexdigest()
            )
            async with AsyncExitStack() as workers:
                await workers.enter_async_context(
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
                        ],
                    )
                )
                await workers.enter_async_context(
                    Worker(
                        client,
                        task_queue=TASK_ARTIFACT_TASK_QUEUE,
                        activities=[
                            artifacts.inspect_task_artifact,
                            artifacts.stage_task_artifact,
                            artifacts.commit_approved_task,
                        ],
                    )
                )
                for case in ("success", "approval"):
                    task = await tasks.create_task(
                        owner,
                        business_key="s7-legacy-" + uuid4().hex,
                        workspace_id=ids["workspace"],
                        employee_release_id=ids["release"],
                        goal="Exact S4 native compatibility reproduction",
                        risk_level="high" if case == "approval" else "low",
                        artifact_id=ids["artifact"],
                        artifact_version=1,
                        expected_checksum=checksum,
                        require_approval=case == "approval",
                        approver_principal_id=ids["approver"] if case == "approval" else None,
                        reason="S7 pre-budget history proof",
                        idempotency_key=uuid4().hex,
                    )
                    assert (await starter.run_once("s7-legacy-start")).acknowledged == 1
                    chain = await tasks.get_execution(owner, task.id)
                    handle = client.get_workflow_handle(
                        task_workflow_id(ids["tenant"], task.id), run_id=chain.first_run_id
                    )
                    if case == "approval":
                        approval_id, _ = await _wait_for_round(engine, task.id, 1)
                        await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=1,
                            command_id=uuid4(),
                            decision_kind="approved",
                            conditions=None,
                            reason="Approve exact legacy reproduction",
                        )
                        assert (await updater.run_once("s7-legacy-approve")).acknowledged == 1
                    await asyncio.wait_for(handle.result(), timeout=30)
                    histories = [await handle.fetch_history()]
                    if case == "approval":
                        child = client.get_workflow_handle(
                            f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r1"
                        )
                        histories.append(await child.fetch_history())
                    execution = OpenWorkflowExecution(
                        ids["tenant"], task.id, namespace, handle.id, chain.first_run_id
                    )
                    receipt = await temporal.describe_close(execution)
                    assert receipt is not None and receipt.close_status == "completed"
                    await dispatch_store.record_close(execution, receipt)
                    records.append(
                        {
                            "case": case,
                            "approval_required": case == "approval",
                            "close_status": "completed",
                            "tenant_id": str(ids["tenant"]),
                            "task_id": str(task.id),
                            "histories": histories,
                            "namespace": namespace,
                            "project": project,
                            "database": database,
                        }
                    )
            # No Activity poller for this case: real cancellation before any side effect.
            task = await tasks.create_task(
                owner,
                business_key="s7-legacy-" + uuid4().hex,
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                goal="Exact S4 cancellation before Activity starts",
                risk_level="low",
                artifact_id=ids["artifact"],
                artifact_version=1,
                expected_checksum=checksum,
                require_approval=False,
                reason="S7 legacy cancellation",
                idempotency_key=uuid4().hex,
            )
            assert (await starter.run_once("s7-legacy-cancel-start")).acknowledged == 1
            chain = await tasks.get_execution(owner, task.id)
            handle = client.get_workflow_handle(
                task_workflow_id(ids["tenant"], task.id), run_id=chain.first_run_id
            )
            for _ in range(100):
                history = await handle.fetch_history()
                if any(
                    event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_SCHEDULED")
                    for event in history.events
                ):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("Legacy cancellation never reached actual Activity schedule")
            # S4 predates the S5 business request_cancel Update. Reproduce its
            # native cancellation History, not an unsupported newer API command.
            # Current authorized business cancellation remains a separate gate.
            await handle.cancel()
            try:
                await asyncio.wait_for(handle.result(), timeout=30)
            except WorkflowFailureError:
                pass
            else:
                raise AssertionError("Legacy cancellation did not close as canceled")
            execution = OpenWorkflowExecution(
                ids["tenant"], task.id, namespace, handle.id, chain.first_run_id
            )
            receipt = await temporal.describe_close(execution)
            assert receipt is not None and receipt.close_status == "cancelled"
            await dispatch_store.record_close(execution, receipt)
            records.append(
                {
                    "case": "cancel",
                    "approval_required": False,
                    "close_status": "cancelled",
                    "tenant_id": str(ids["tenant"]),
                    "task_id": str(task.id),
                    "histories": [await handle.fetch_history()],
                    "namespace": namespace,
                    "project": project,
                    "database": database,
                }
            )
            process.terminate()
            output, _ = await asyncio.wait_for(process.communicate(), timeout=30)
            assert process.returncode == 0 and b"S6_ARCHIVED_WORKER_DRAINED" in output
            process = None
        return records
    finally:
        if process is not None and process.returncode is None:
            process.terminate()
            await asyncio.wait_for(process.communicate(), timeout=30)
        await engine.dispose()
        await migration.dispose()
