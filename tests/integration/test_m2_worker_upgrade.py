"""Real S5 source hands the original waiting input/approval Runs to compatible S6 code."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    AuthorizationService,
    OpenWorkflowExecution,
    ResourceConflict,
    TaskCommandService,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_object_store import S3ObjectStore, build_object_key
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
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_temporal_workflows.history import verify_worker_build_history
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.integration.test_m1_role_matrix import seed_baseline_role
from tests.integration.test_m2_approval_delivery import (
    _wait_for_input_request,
    _wait_for_round,
)
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)
from tests.m2_history_archive import capture_fixture_history

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "701b19b"
OLD_BUILD = "gridcrew-m2-s5-701b19b"
NEW_BUILD = "gridcrew-m2-s6-compatible-v1"


async def _git(*arguments: str) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "git",
        *arguments,
        cwd=ROOT,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, error = await asyncio.wait_for(process.communicate(), timeout=20)
    if process.returncode != 0:
        raise RuntimeError("exact S5 source is required, not skipped: " + error.decode())
    return output


async def _read_ready(process: asyncio.subprocess.Process) -> dict[str, str]:
    assert process.stdout is not None
    for _ in range(100):
        line = await asyncio.wait_for(process.stdout.readline(), timeout=20)
        if not line:
            raise AssertionError("archived Worker exited before it was ready")
        if line.startswith(b"S6_ARCHIVED_WORKER_READY "):
            return dict(json.loads(line.split(b" ", 1)[1]))
    raise AssertionError("archived Worker did not report verified source readiness")


@pytest.mark.integration
async def test_locked_time_skipping_metadata_is_scoped_even_without_started_workflow_id() -> None:
    """Native metadata probe only: no business Task, DB fact or completion is fabricated."""
    from gridcrew_contracts import TaskWorkflowInput

    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=str(ROOT / ".tools/temporal-test-server"),
    ) as environment:
        request = TaskWorkflowInput(
            tenant_id=uuid4(),
            task_id=uuid4(),
            correlation_id="s6-metadata-probe",
            trace_id="a" * 32,
        )
        handle = await environment.client.start_workflow(
            DigitalEmployeeTaskWorkflow.run,
            request,
            id="s6-metadata-probe-" + uuid4().hex,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            memo={
                "gridcrew_tenant_id": str(request.tenant_id),
                "gridcrew_task_id": str(request.task_id),
            },
        )
        description = await handle.describe()
        history = await handle.fetch_history()
        started = history.events[0].workflow_execution_started_event_attributes
        # Actual locked test-server difference, not patched history.
        assert started.workflow_id == ""
        assert history.run_id == description.run_id
        execution = OpenWorkflowExecution(
            request.tenant_id,
            request.task_id,
            description.namespace,
            description.id,
            description.run_id,
        )
        observer = TemporalTaskClient(environment.client)
        assert await observer.observe_worker_builds(execution) == ()
        with pytest.raises(ValueError, match="scoped Task"):
            await observer.observe_worker_builds(replace(execution, task_id=uuid4()))


@pytest.mark.integration
async def test_original_waiting_input_and_approval_resume_across_actual_worker_source_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.fail("Worker compatibility requires the locked real Temporal Server")
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    await asyncio.to_thread(command.check, Config(ROOT / "migrations/alembic.ini"))
    migration_engine = create_async_engine(migration_url)
    engine = create_async_engine(application_url)
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s3-test",
    )
    storage = S3ObjectStore(settings)
    await asyncio.to_thread(storage.ensure_bucket)
    old_process: asyncio.subprocess.Process | None = None
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        ids["approver"] = uuid4()
        async with migration_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:approver, 'human', 'active', 'S6 upgrade approver', 1)"
                ),
                ids,
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:id, :tenant, :approver, 'active', 1, :system, :system)"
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
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) "
                    "SELECT :id, :tenant, :approver, r.id, 'workspace', NULL, :workspace, "
                    "'active', 1, :system, :system FROM access_roles r "
                    "WHERE r.tenant_id=:tenant AND r.business_key='tenant_admin'"
                ),
                {**ids, "id": uuid4()},
            )
        await asyncio.to_thread(
            storage.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        owner = await _real_oidc_subject(migration_engine, engine, settings, ids)
        approver = await _real_oidc_subject(
            migration_engine,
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
        owned_tasks = []
        for state in ("input", "approval"):
            owned_tasks.append(
                await tasks.create_task(
                    owner,
                    business_key=f"s6-upgrade-{state}-{uuid4().hex}",
                    workspace_id=ids["workspace"],
                    employee_release_id=ids["release"],
                    goal="Continue the original waiting Task across actual source builds",
                    risk_level="high",
                    artifact_id=ids["artifact"],
                    artifact_version=1,
                    expected_checksum=checksum,
                    require_approval=True,
                    approver_principal_id=ids["approver"],
                    reason="S6 Worker compatibility",
                    idempotency_key=f"s6-upgrade-{uuid4().hex}",
                )
            )
        client = await Client.connect(address, data_converter=DATA_CONVERTER)
        temporal = TemporalTaskClient(client)
        dispatch_store = SqlTemporalDispatchStore.from_engine(engine)
        starter = TemporalDispatchService(
            authorization, dispatch_store, temporal, environment="test"
        )
        command_store = SqlTaskCommandStore.from_engine(engine)
        commands = TaskCommandService(
            authorization, SqlTaskStore.from_engine(engine), command_store
        )
        dispatcher = TemporalCommandDispatchService(command_store, TemporalCommandClient(client))
        control_store = SqlTaskActivityStore.from_engine(engine)
        control = TaskControlActivities(control_store, SqlTaskCompensationStore.from_engine(engine))
        approvals = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine))
        inputs = InputControlActivities(SqlInputActivityStore.from_engine(engine))
        artifacts = ArtifactActivities(
            storage, settings.s3_bucket, control_store, environment="test"
        )
        source_commit = (await _git("rev-parse", BASELINE + "^{commit}")).decode().strip()
        await _git("merge-base", "--is-ancestor", source_commit, "HEAD")
        archive = await _git(
            "archive",
            "--format=tar",
            source_commit,
            "packages/py/contracts",
            "packages/py/domain",
            "packages/py/temporal_workflows",
        )
        replayer = Replayer(
            workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
            data_converter=DATA_CONVERTER,
        )
        with tempfile.TemporaryDirectory(prefix="gridcrew-s6-source-") as temporary:
            source_root = Path(temporary)
            with tarfile.open(fileobj=io.BytesIO(archive)) as historical:
                historical.extractall(source_root, filter="data")
            old_process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(ROOT / "tests/integration/m2_compatible_worker_process.py"),
                "--source-root",
                str(source_root),
                "--source-commit",
                source_commit,
                "--address",
                address,
                "--build",
                OLD_BUILD,
                cwd=ROOT,
                env={"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"},
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            ready = await _read_ready(old_process)
            assert ready["commit"] == source_commit and ready["build_id"] == OLD_BUILD
            assert (
                ready["task_source_sha256"]
                == hashlib.sha256(
                    await _git(
                        "show",
                        source_commit + ":packages/py/temporal_workflows/src/"
                        "gridcrew_temporal_workflows/task.py",
                    )
                ).hexdigest()
            )
            assert (
                ready["contracts_source_sha256"]
                == hashlib.sha256(
                    await _git(
                        "show",
                        source_commit + ":packages/py/contracts/src/gridcrew_contracts/__init__.py",
                    )
                ).hexdigest()
            )
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(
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
                await stack.enter_async_context(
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
                assert (await starter.run_once("s6-upgrade-start")).acknowledged == 2
                original_runs = []
                for task in owned_tasks:
                    await _wait_for_round(engine, task.id, 1)
                    original_runs.append((await tasks.get_execution(owner, task.id)).first_run_id)
                approval_id, _ = await _wait_for_round(engine, owned_tasks[0].id, 1)
                await commands.submit_approval_decision(
                    approver,
                    approval_id=approval_id,
                    round=1,
                    command_id=uuid4(),
                    decision_kind="changes_requested",
                    conditions=None,
                    reason="Original S5 Task must wait for an input revision",
                )
                assert (await dispatcher.run_once("s6-upgrade-wait-input")).acknowledged == 1
                assert await _wait_for_input_request(commands, owner, owned_tasks[0].id) == 1
                for task, run_id, phase in zip(
                    owned_tasks, original_runs, ("waiting_input", "waiting_approval"), strict=True
                ):
                    handle = client.get_workflow_handle(
                        task_workflow_id(ids["tenant"], task.id), run_id=run_id
                    )
                    assert (await handle.query("state"))["phase"] == phase
                    parent = await handle.fetch_history()
                    assert "m2-s6-task-continue-as-new-v1" not in parent.to_json()
                    await replayer.replay_workflow(parent)
                    child_id = f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r1"
                    child_history = await client.get_workflow_handle(child_id).fetch_history()
                    await replayer.replay_workflow(child_history)
                    assert (await handle.query("state"))["phase"] == phase
                    await capture_fixture_history(
                        case=phase,
                        client=client,
                        histories=[parent, child_history],
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                        observed_phase=phase,
                        producer="tests/integration/test_m2_worker_upgrade.py",
                        archived_worker_source_commit=source_commit,
                    )
                # Do not overlap incompatible pollers or allow a new CAN payload to reach S5 code.
                old_process.terminate()
                output, _ = await asyncio.wait_for(old_process.communicate(), timeout=30)
                assert old_process.returncode == 0 and b"S6_ARCHIVED_WORKER_DRAINED" in output
                old_process = None
                async with Worker(
                    client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                    build_id=NEW_BUILD,
                    graceful_shutdown_timeout=timedelta(seconds=20),
                ):
                    input_command = uuid4()
                    await commands.submit_input_revision(
                        owner,
                        task_id=owned_tasks[0].id,
                        round=1,
                        command_id=input_command,
                        review_context="Synthetic input after compatible source upgrade",
                        reason="Continue, not replace, the original waiting Task",
                    )
                    assert (await dispatcher.run_once("s6-upgrade-input")).acknowledged == 1
                    assert (
                        await commands.get_receipt(
                            owner, task_id=owned_tasks[0].id, command_id=input_command
                        )
                    ).run_id == original_runs[0]
                    for task, run_id, round_number in zip(
                        owned_tasks, original_runs, (2, 1), strict=True
                    ):
                        approval_id, _ = await _wait_for_round(engine, task.id, round_number)
                        command_id = uuid4()
                        await commands.submit_approval_decision(
                            approver,
                            approval_id=approval_id,
                            round=round_number,
                            command_id=command_id,
                            decision_kind="approved",
                            conditions=None,
                            reason="Approve the original Task after the source upgrade",
                        )
                        assert (await dispatcher.run_once("s6-upgrade-approve")).acknowledged == 1
                        workflow_id = task_workflow_id(ids["tenant"], task.id)
                        handle = client.get_workflow_handle(workflow_id, run_id=run_id)
                        result = TaskWorkflowResult.model_validate(
                            await asyncio.wait_for(handle.result(), timeout=30)
                        )
                        assert result.task_id == task.id and result.run_id == run_id
                        execution = OpenWorkflowExecution(
                            ids["tenant"], task.id, client.namespace, workflow_id, run_id
                        )
                        observations = await temporal.observe_worker_builds(execution)
                        assert {item.build_id for item in observations} == {OLD_BUILD, NEW_BUILD}
                        assert observations[0].build_id == OLD_BUILD
                        assert observations[-1].build_id == NEW_BUILD
                        await dispatch_store.record_worker_builds(execution, observations)
                        await dispatch_store.record_worker_builds(execution, observations)
                        with pytest.raises(ResourceConflict, match="event changed"):
                            await dispatch_store.record_worker_builds(
                                execution, (replace(observations[0], build_id="incorrect-build"),)
                            )
                        with pytest.raises(ResourceConflict, match="scoped acknowledged"):
                            await dispatch_store.record_worker_builds(
                                replace(execution, tenant_id=uuid4()), observations
                            )
                        receipt = await temporal.describe_close(execution)
                        assert receipt is not None and receipt.close_status == "completed"
                        await dispatch_store.record_close(execution, receipt)
                        chain = await tasks.get_execution(owner, task.id)
                        assert chain.first_run_id == chain.current_run_id == run_id
                        assert chain.current_generation == 1 and len(chain.runs) == 1
                        assert chain.workflow_build_id == "gridcrew-m2-file-verifier-v1"
                        assert chain.runs[0].worker_build_observations == observations
                        assert chain.workflow_build_id not in {x.build_id for x in observations}
                        complete = await tasks.get_task(owner, task.id)
                        assert (
                            complete.execution is not None
                            and complete.execution.state == "completed"
                        )
                        assert len(complete.deliverables) == 1
                        key = build_object_key(
                            f"artifacts/task-{task.id.hex}/verification-result-v1.json",
                            environment="test",
                            tenant_id=str(ids["tenant"]),
                        )
                        body = await asyncio.to_thread(storage.get_bytes, key)
                        assert hashlib.sha256(body).hexdigest() == result.output_checksum
                        history = await handle.fetch_history()
                        with pytest.raises(ValueError, match="execution identity"):
                            await verify_worker_build_history(
                                history,
                                workflow_id=workflow_id,
                                run_id=str(uuid4()),
                                tenant_id=ids["tenant"],
                                task_id=task.id,
                            )
                        with pytest.raises(ValueError, match="scoped Task"):
                            await verify_worker_build_history(
                                history,
                                workflow_id=workflow_id,
                                run_id=run_id,
                                tenant_id=uuid4(),
                                task_id=task.id,
                            )
                        assert not any(
                            event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_FAILED")
                            for event in history.events
                        )
                        await replayer.replay_workflow(history)
                        completed_histories = [history]
                        for child_round in range(1, round_number + 1):
                            child_id = (
                                f"gc-approval-v1-{ids['tenant'].hex}-{task.id.hex}-r{child_round}"
                            )
                            child_history = await client.get_workflow_handle(
                                child_id
                            ).fetch_history()
                            await replayer.replay_workflow(child_history)
                            completed_histories.append(child_history)
                        if task.id == owned_tasks[0].id:
                            await capture_fixture_history(
                                case="success",
                                client=client,
                                histories=completed_histories,
                                tenant_id=ids["tenant"],
                                task_id=task.id,
                                observed_phase=(await handle.query("state"))["phase"],
                                producer="tests/integration/test_m2_worker_upgrade.py",
                                archived_worker_source_commit=source_commit,
                            )
                        async with engine.connect() as connection:
                            counts = (
                                await connection.execute(
                                    text(
                                        "SELECT (SELECT count(*) FROM task_deliverables "
                                        "WHERE task_id=:task) deliveries, "
                                        "(SELECT count(*) FROM activity_operations "
                                        "WHERE task_id=:task) operations, "
                                        "(SELECT count(*) FROM evidence "
                                        "WHERE id=:evidence) evidence, "
                                        "(SELECT count(*) FROM workflow_worker_build_observations "
                                        "WHERE task_id=:task) builds"
                                    ),
                                    {"task": task.id, "evidence": result.evidence_id},
                                )
                            ).one()
                            assert counts.deliveries == counts.operations == counts.evidence == 1
                            assert counts.builds == len(observations)
                        with pytest.raises(DBAPIError, match="immutable"):
                            async with engine.begin() as connection:
                                await connection.execute(
                                    text(
                                        "UPDATE workflow_worker_build_observations "
                                        "SET build_id='changed' "
                                        "WHERE task_id=:task"
                                    ),
                                    {"task": task.id},
                                )
                        with pytest.raises(DBAPIError, match="fk_worker_build_observations_run"):
                            async with engine.begin() as connection:
                                await connection.execute(
                                    text(
                                        "INSERT INTO workflow_worker_build_observations "
                                        "(tenant_id, task_id, run_id, event_id, "
                                        "build_id, observed_at) "
                                        "VALUES (:tenant, :task, :run, 999999, 'foreign', now())"
                                    ),
                                    {
                                        "tenant": ids["tenant"],
                                        "task": task.id,
                                        "run": next(
                                            item for item in original_runs if item != run_id
                                        ),
                                    },
                                )
    finally:
        if old_process is not None and old_process.returncode is None:
            old_process.terminate()
            await asyncio.wait_for(old_process.communicate(), timeout=30)
        await engine.dispose()
        await migration_engine.dispose()
