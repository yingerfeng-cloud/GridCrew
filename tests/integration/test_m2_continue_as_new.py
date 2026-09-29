"""Real formal Task crosses a native Run boundary and preserves durable commands."""

from __future__ import annotations

import asyncio
import hashlib
import os
from contextlib import AsyncExitStack
from dataclasses import replace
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
    WorkflowHistoryUnavailable,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    CommandProcessingResult,
    InputCommandMessage,
    TaskWorkflowResult,
)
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
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    HumanApprovalWorkflow,
)
from gridcrew_temporal_workflows.history import (
    ContinuationObservationPending,
    verify_continuation_histories,
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_runs import TaskRunActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowUpdateFailedError
from temporalio.worker import Replayer, Worker

from tests.integration.m2_native_run_poll_gate import NativeRunPollGate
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

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("checkpoint_rounds", "hold_new_run"), [(8, False), (16, False), (8, True)]
)
async def test_formal_task_continue_as_new_preserves_chain_and_command_deduplication(
    monkeypatch: pytest.MonkeyPatch,
    checkpoint_rounds: int,
    hold_new_run: bool,
) -> None:
    migration_url, application_url = _database_urls()
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.fail("native Continue-As-New requires the locked real Temporal Server")
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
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
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        ids["approver"] = uuid4()
        async with migration_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:approver, 'human', 'active', 'S6 approver', 1)"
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
        task_store = SqlTaskStore.from_engine(engine)
        tasks = TaskService(authorization, task_store, environment="test")
        task = await tasks.create_task(
            owner,
            business_key=f"s6-continue-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="Verify a real file across native Runs",
            risk_level="high",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=True,
            approver_principal_id=ids["approver"],
            reason="S6 native continuation",
            idempotency_key=f"s6-continue-{uuid4().hex}",
        )
        client = await Client.connect(address, data_converter=DATA_CONVERTER)
        dispatch_store = SqlTemporalDispatchStore.from_engine(engine)
        task_client = TemporalTaskClient(client)
        starter = TemporalDispatchService(
            authorization, dispatch_store, task_client, environment="test"
        )
        command_store = SqlTaskCommandStore.from_engine(engine)
        commands = TaskCommandService(authorization, task_store, command_store)
        dispatcher = TemporalCommandDispatchService(command_store, TemporalCommandClient(client))
        control_store = SqlTaskActivityStore.from_engine(engine)
        control = TaskControlActivities(control_store, SqlTaskCompensationStore.from_engine(engine))
        approvals = ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine))
        inputs = InputControlActivities(SqlInputActivityStore.from_engine(engine))
        runs = TaskRunActivities(dispatch_store, client)
        artifacts = ArtifactActivities(
            storage, settings.s3_bucket, control_store, environment="test"
        )
        workflow_id = task_workflow_id(ids["tenant"], task.id)
        async with AsyncExitStack() as stack:
            gate = None
            workflow_client = client
            if hold_new_run:
                gate = await stack.enter_async_context(NativeRunPollGate(address, workflow_id))
                workflow_client = await Client.connect(
                    f"127.0.0.1:{gate.port}", data_converter=DATA_CONVERTER
                )
            workflow_worker = Worker(
                workflow_client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                build_id="gridcrew-m2-s6-can-evidence-v1",
            )
            await stack.enter_async_context(workflow_worker)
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
                        runs.register_continued_run,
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
            assert (await starter.run_once("s6-can-start")).acknowledged >= 1
            workflow_id = task_workflow_id(ids["tenant"], task.id)
            original = await tasks.get_execution(owner, task.id)
            first_run_id = original.first_run_id
            if gate is not None:
                gate.first_run_id = first_run_id
            old_input_id = None
            for round_number in range(1, checkpoint_rounds + 1):
                approval_id, _ = await _wait_for_round(engine, task.id, round_number)
                await commands.submit_approval_decision(
                    approver,
                    approval_id=approval_id,
                    round=round_number,
                    command_id=uuid4(),
                    decision_kind="changes_requested",
                    conditions=None,
                    reason="Request a real append-only input revision",
                )
                assert (await dispatcher.run_once("s6-can-approval")).acknowledged == 1
                input_round = await _wait_for_input_request(commands, owner, task.id)
                command_id = uuid4()
                old_input_id = old_input_id or command_id
                await commands.submit_input_revision(
                    owner,
                    task_id=task.id,
                    round=input_round,
                    command_id=command_id,
                    review_context=f"Owned S6 revision {input_round}",
                    reason="Actual requested input",
                )
                assert (await dispatcher.run_once("s6-can-input")).acknowledged == 1
            if gate is not None:
                await asyncio.wait_for(gate.held.wait(), timeout=20)
                assert gate.held_run_id is not None and gate.held_run_id != first_run_id
                # Stop this exact poller's transport and await its real shutdown;
                # never race a sleep against new-Run execution or alter the Workflow.
                stopping = asyncio.create_task(workflow_worker.shutdown())
                await gate.disconnect()
                await asyncio.wait_for(stopping, timeout=20)
                assert workflow_worker.is_shutdown and not workflow_worker.is_running
                parent_history = await client.get_workflow_handle(
                    workflow_id, run_id=first_run_id
                ).fetch_history()
                pending_history = await client.get_workflow_handle(
                    workflow_id, run_id=gate.held_run_id
                ).fetch_history()
                assert parent_history.events[-1].event_type == EventType.Value(
                    "EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW"
                )
                assert not any(
                    event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
                    for event in pending_history.events
                )
                with pytest.raises(ContinuationObservationPending, match="Workflow Task"):
                    await verify_continuation_histories(
                        parent_history,
                        pending_history,
                        workflow_id=workflow_id,
                        parent_run_id=first_run_id,
                        run_id=gate.held_run_id,
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                    )
                parent_execution = OpenWorkflowExecution(
                    ids["tenant"], task.id, client.namespace, workflow_id, first_run_id
                )
                with pytest.raises(WorkflowHistoryUnavailable):
                    await task_client.describe_close(parent_execution)
                assert await starter.reconcile_closed(limit=500) >= 0
                pending = await tasks.get_task(owner, task.id)
                assert pending.execution is not None
                assert pending.execution.sync_status == "unknown"
                assert pending.execution.state not in {"completed", "failed", "cancelled"}
                assert not pending.deliverables
                chain = await tasks.get_execution(owner, task.id)
                assert chain.current_generation == 1 and chain.current_run_id == first_run_id
                assert all(run.run_id != gate.held_run_id for run in chain.runs)
                assert (
                    await task_client.observe_worker_builds(
                        replace(parent_execution, run_id=gate.held_run_id)
                    )
                    == ()
                )
                await stack.enter_async_context(
                    Worker(
                        client,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                        build_id="gridcrew-m2-s6-can-evidence-v1",
                    )
                )
            next_round = checkpoint_rounds + 1
            approval_id, _ = await _wait_for_round(engine, task.id, next_round)
            execution = await tasks.get_execution(owner, task.id)
            generation = 1 + checkpoint_rounds // 8
            assert execution.first_run_id == first_run_id
            assert execution.current_generation == generation
            assert execution.current_run_id != first_run_id
            assert len(execution.runs) == generation
            for previous, current in zip(execution.runs, execution.runs[1:], strict=False):
                assert previous.close_status == "continued_as_new"
                assert current.parent_run_id == previous.run_id
                assert current.worker_build_id == "gridcrew-m2-s6-can-evidence-v1"
            current_handle = client.get_workflow_handle(
                workflow_id, run_id=execution.current_run_id
            )
            state_before = await current_handle.query("state")
            assert old_input_id is not None
            with pytest.raises(WorkflowUpdateFailedError):
                await current_handle.execute_update(
                    "provide_input",
                    InputCommandMessage(
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                        command_id=old_input_id,
                        round=2,
                    ),
                    id=f"s6-wrong-round-{old_input_id}",
                    result_type=CommandProcessingResult,
                )
            repeated = await current_handle.execute_update(
                "provide_input",
                InputCommandMessage(
                    tenant_id=ids["tenant"], task_id=task.id, command_id=old_input_id, round=1
                ),
                id=f"s6-retransport-{old_input_id}",
                result_type=CommandProcessingResult,
            )
            assert repeated.phase == "completed" and repeated.input_revision is not None
            assert repeated.input_revision.round == 1
            assert await current_handle.query("state") == state_before
            with pytest.raises(ValueError):
                await SqlInputActivityStore.from_engine(engine).accept(
                    InputCommandMessage(
                        tenant_id=ids["tenant"], task_id=uuid4(), command_id=old_input_id, round=1
                    ),
                    workflow_id=workflow_id,
                    run_id=execution.current_run_id,
                )
            first_history = await client.get_workflow_handle(
                workflow_id, run_id=first_run_id
            ).fetch_history()
            current_history = await current_handle.fetch_history()
            parent_run_id = execution.runs[-2].run_id
            parent_history = await client.get_workflow_handle(
                workflow_id, run_id=parent_run_id
            ).fetch_history()
            verified = await verify_continuation_histories(
                parent_history,
                current_history,
                workflow_id=workflow_id,
                parent_run_id=parent_run_id,
                run_id=execution.current_run_id,
                tenant_id=ids["tenant"],
                task_id=task.id,
            )
            assert verified.run_generation == generation
            assert (
                sum(
                    event.event_type
                    == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_UPDATE_COMPLETED")
                    for event in first_history.events
                )
                == 8
            )
            assert len(verified.request.model_dump_json().encode()) < 16384
            with pytest.raises(ValueError):
                await verify_continuation_histories(
                    parent_history,
                    current_history,
                    workflow_id=workflow_id,
                    parent_run_id=str(uuid4()),
                    run_id=execution.current_run_id,
                    tenant_id=ids["tenant"],
                    task_id=task.id,
                )
            with pytest.raises(ValueError):
                await verify_continuation_histories(
                    parent_history,
                    current_history,
                    workflow_id=workflow_id,
                    parent_run_id=parent_run_id,
                    run_id=execution.current_run_id,
                    tenant_id=uuid4(),
                    task_id=task.id,
                )
            projected_before = (await tasks.get_task(owner, task.id)).execution
            for _ in range(2):
                async with async_sessionmaker(engine)() as session, session.begin():
                    await _append_execution_event(
                        session,
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                        namespace=client.namespace,
                        workflow_id=workflow_id,
                        run_id=first_run_id,
                        state="completed",
                        progress=100,
                        source="activity",
                        source_event_id=f"activity:s6-owned-late:{task.id}",
                        observed_at=verified.started_at,
                        actor_id=ids["owner"],
                        correlation_id=owner.correlation_id,
                        trace_id=owner.trace_id,
                        detail_code=None,
                        run_sequence=9999,
                    )
            assert (await tasks.get_task(owner, task.id)).execution == projected_before
            parent_execution = OpenWorkflowExecution(
                tenant_id=ids["tenant"],
                task_id=task.id,
                namespace=client.namespace,
                workflow_id=workflow_id,
                run_id=first_run_id,
            )
            receipt = await task_client.describe_close(parent_execution)
            assert receipt is not None and receipt.continued_run is not None
            await dispatch_store.record_close(parent_execution, receipt)
            with pytest.raises(ResourceConflict):
                await dispatch_store.record_close(
                    parent_execution, replace(receipt, close_event_id=receipt.close_event_id + 1)
                )
            await commands.submit_approval_decision(
                approver,
                approval_id=approval_id,
                round=next_round,
                command_id=uuid4(),
                decision_kind="changes_requested",
                conditions=None,
                reason="Verify new Run receipt",
            )
            assert (await dispatcher.run_once("s6-new-run-approval")).acknowledged == 1
            input_round = await _wait_for_input_request(commands, owner, task.id)
            new_command_id = uuid4()
            await commands.submit_input_revision(
                owner,
                task_id=task.id,
                round=input_round,
                command_id=new_command_id,
                review_context="New Run revision",
                reason="Continue the original Task",
            )
            assert (await dispatcher.run_once("s6-new-run-input")).acknowledged == 1
            new_receipt = await commands.get_receipt(
                owner, task_id=task.id, command_id=new_command_id
            )
            assert new_receipt.run_generation == generation
            assert new_receipt.run_id == execution.current_run_id
            approval_id, _ = await _wait_for_round(engine, task.id, next_round + 1)
            await commands.submit_approval_decision(
                approver,
                approval_id=approval_id,
                round=next_round + 1,
                command_id=uuid4(),
                decision_kind="approved",
                conditions=None,
                reason="Real final byte verification",
            )
            assert (await dispatcher.run_once("s6-final-approval")).acknowledged == 1
            result = TaskWorkflowResult.model_validate(
                await asyncio.wait_for(current_handle.result(), timeout=30)
            )
            assert result.task_id == task.id and result.run_id == execution.current_run_id
            current_execution = OpenWorkflowExecution(
                tenant_id=ids["tenant"],
                task_id=task.id,
                namespace=client.namespace,
                workflow_id=workflow_id,
                run_id=execution.current_run_id,
            )
            final_receipt = await task_client.describe_close(current_execution)
            assert final_receipt is not None and final_receipt.close_status == "completed"
            await dispatch_store.record_close(current_execution, final_receipt)
            for run in execution.runs:
                observed_run = replace(current_execution, run_id=run.run_id)
                observations = await task_client.observe_worker_builds(observed_run)
                assert observations and {item.build_id for item in observations} == {
                    "gridcrew-m2-s6-can-evidence-v1"
                }
                await dispatch_store.record_worker_builds(observed_run, observations)
            builds_view = await tasks.get_execution(owner, task.id)
            assert builds_view.workflow_build_id == "gridcrew-m2-file-verifier-v1"
            assert all(run.worker_build_observations for run in builds_view.runs)
            completed = await tasks.get_task(owner, task.id)
            assert completed.execution is not None
            assert completed.execution.run_generation == generation
            assert completed.execution.state == "completed"
            sequence = completed.execution.chain_sequence
            await dispatch_store.record_close(parent_execution, receipt)
            assert (await tasks.get_task(owner, task.id)).execution == completed.execution
            assert sequence > 1 and len(completed.deliverables) == 1
            key = build_object_key(
                f"artifacts/task-{task.id.hex}/verification-result-v1.json",
                environment="test",
                tenant_id=str(ids["tenant"]),
            )
            body = await asyncio.to_thread(storage.get_bytes, key)
            assert hashlib.sha256(body).hexdigest() == result.output_checksum
            async with engine.connect() as connection:
                counts = (
                    await connection.execute(
                        text(
                            "SELECT (SELECT count(*) FROM input_revisions "
                            "WHERE task_id=:task) revisions, "
                            "(SELECT count(*) FROM task_deliverables "
                            "WHERE task_id=:task) deliveries, "
                            "(SELECT count(*) FROM activity_operations "
                            "WHERE task_id=:task) operations, "
                            "(SELECT count(*) FROM command_receipts WHERE command_id=:command "
                            "AND phase='completed') old_receipts, "
                            "(SELECT count(*) FROM evidence WHERE id=:evidence) evidence, "
                            "(SELECT count(*) FROM audit_events WHERE object_id=:task "
                            "AND action='execution:late_event') late_audits"
                        ),
                        {"task": task.id, "command": old_input_id, "evidence": result.evidence_id},
                    )
                ).one()
            assert tuple(counts) == (checkpoint_rounds + 1, 1, 1, 1, 1, 1)
            replayer = Replayer(
                workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
                data_converter=DATA_CONVERTER,
            )
            for old_run in execution.runs[:-1]:
                await replayer.replay_workflow(
                    await client.get_workflow_handle(
                        workflow_id, run_id=old_run.run_id
                    ).fetch_history()
                )
            final_history = await current_handle.fetch_history()
            assert final_history.events[-1].event_type == EventType.Value(
                "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
            )
            await replayer.replay_workflow(final_history)
    finally:
        await engine.dispose()
        await migration_engine.dispose()
