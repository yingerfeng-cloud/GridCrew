"""Independent S8 M2-13 route checks against real owned OIDC/DB/S3/Temporal.

Positive commands prove HTTP authorization and persistence, not business
completion. Existing native approval/cancellation/recovery gates prove execution.
No pre-existing user stack is accepted and no service is provisioned here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    TaskCommandService,
    TaskService,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher.main import TemporalCommandClient, TemporalTaskClient
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlApprovalActivityStore,
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlInputActivityStore,
    SqlScheduleControlStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCommandStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.approval_activities import ApprovalControlActivities
from gridcrew_worker_tool.input_activities import InputControlActivities
from gridcrew_worker_tool.task_lifecycle import TaskLifecycleActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client

from scripts.m2_verification_restore import write_private_json
from scripts.verification_support import jwt_subject, service_access_token
from tests.integration.m2_s8_scope_support import (
    SCOPE_ACTIONS,
    add_principal,
    business_snapshot,
    clone_source,
    evidence_payload,
    fixture_subject,
    grant_role,
    object_key,
    owned_database,
    schedule_payload,
    task_payload,
    wait_until,
)
from tests.integration.test_m2_approval_delivery import (
    _browser_session_token,
    _start_workers,
    _wait_for_round,
)
from tests.integration.test_m2_task_compensation import (
    _FailedUntilReleased,
    _PausedRecordControl,
    _wait_phase,
)
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _real_oidc_subject,
    _seed_task_source,
)


@pytest.mark.integration
@pytest.mark.parametrize("scope_type", ["workspace", "organization"])
@pytest.mark.parametrize("conditions", [{}, {"tenant": "actor"}], ids=["empty", "tenant-actor"])
async def test_real_scoped_routes_reject_outside_targets_without_business_writes(
    monkeypatch: pytest.MonkeyPatch,
    scope_type: str,
    conditions: dict[str, object],
    pytestconfig: pytest.Config,
    tmp_path: Path,
) -> None:
    database, migration_url, application_url = await owned_database()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration = create_async_engine(migration_url)
    engine = create_async_engine(application_url)
    bucket = "gridcrew-m2-s8-scope-" + uuid4().hex
    namespace = "m2-s8-scope-" + uuid4().hex
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket=bucket,
        temporal_address=os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        temporal_namespace=namespace,
    )
    objects = S3ObjectStore(settings)
    await asyncio.to_thread(objects.ensure_bucket)
    runtime: InfrastructureRuntime | None = None
    checks: list[dict[str, object]] = []
    result_file = pytestconfig.getoption("m2_result_file", default=None)
    media = result_file.parent if isinstance(result_file, Path) else tmp_path
    label = result_file.stem if isinstance(result_file, Path) else "standalone"
    condition_id = "tenant-actor" if conditions else "empty"
    evidence_path = media / f"{label}-{scope_type}-{condition_id}.scope.json"
    assert not evidence_path.exists()
    try:
        own, checksum = await _seed_task_source(migration)
        other, other_checksum = await _seed_task_source(migration)
        assert other_checksum == checksum
        async with migration.begin() as connection:
            for ids in (own, other):
                await add_principal(connection, ids, "approver")
                # Setup rights are disabled for tested humans before any scope checks.
                ids["owner_setup"] = await grant_role(
                    connection, ids, ids["owner"], scope_type="tenant", conditions={}
                )
                ids["approver_setup"] = await grant_role(
                    connection, ids, ids["approver"], scope_type="tenant", conditions={}
                )
        sibling = await clone_source(migration, own, same_organization=True)
        outside = await clone_source(migration, own, same_organization=False)
        targets = {"own": own, "sibling": sibling, "outside": outside, "other_tenant": other}
        async with migration.begin() as connection:
            for ids in targets.values():
                await add_principal(connection, ids, "service", service=True)
                await grant_role(
                    connection,
                    ids,
                    ids["service"],
                    scope_type="workspace",
                    conditions={},
                    actions=("task:create", "artifact:read", "artifact:download"),
                )
        for ids in targets.values():
            await asyncio.to_thread(
                objects.put_bytes,
                object_key(ids),
                INPUT_BYTES,
                media_type="text/plain",
                checksum=checksum,
            )
        owner = await _real_oidc_subject(migration, engine, settings, own)
        approver = await _real_oidc_subject(
            migration,
            engine,
            settings,
            own,
            principal_key="approver",
            username="local-admin",
            credential_env_name="GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        )
        assert owner.principal_id != approver.principal_id
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
        )
        tasks = TaskService(authorization, SqlTaskStore.from_engine(engine), environment="test")
        command_store = SqlTaskCommandStore.from_engine(engine)
        commands = TaskCommandService(
            authorization, SqlTaskStore.from_engine(engine), command_store
        )
        artifacts = ArtifactService(
            authorization,
            SqlArtifactStore.from_engine(engine),
            objects,
            max_upload_bytes=10485760,
            environment="test",
        )
        # Namespace, not just PostgreSQL data, is unique for each parameter group.
        # Previous waiting executions can never be polled by a new group's DB workers.
        admin = await Client.connect(settings.temporal_address, data_converter=DATA_CONVERTER)
        await admin.workflow_service.register_namespace(
            RegisterNamespaceRequest(
                namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
            )
        )
        native = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            data_converter=DATA_CONVERTER,
        )
        start = TemporalDispatchService(
            authorization,
            SqlTemporalDispatchStore.from_engine(engine),
            TemporalTaskClient(native),
            environment="test",
        )
        updates = TemporalCommandDispatchService(command_store, TemporalCommandClient(native))
        schedule_store = SqlScheduleStore.from_engine(engine)
        schedule_dispatch = ScheduleCreateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(engine),
            TemporalScheduleClient(native),
            batch_size=100,
            lease_duration=timedelta(seconds=30),
        )
        state_dispatch = ScheduleStateDispatchService(
            authorization,
            SqlScheduleControlStore.from_engine(engine),
            schedule_store,
            SqlTaskStore.from_engine(engine),
            TemporalScheduleClient(native),
            environment="test",
            batch_size=100,
            lease_duration=timedelta(seconds=30),
        )

        async def deliver_schedule_creates() -> None:
            batch = await schedule_dispatch.run_once("s8-scope-create")
            assert batch.claimed >= 1 and batch.acknowledged == batch.claimed
            assert (batch.rejected, batch.quarantined, batch.outcome_unknown) == (0, 0, 0)

        async with AsyncExitStack() as workers:
            activities = SqlTaskActivityStore.from_engine(engine)
            compensation = _FailedUntilReleased.from_engine(engine)
            assert isinstance(compensation, _FailedUntilReleased)
            control = _PausedRecordControl(activities, compensation, uuid4())
            await _start_workers(
                workers,
                native,
                control,
                ApprovalControlActivities(SqlApprovalActivityStore.from_engine(engine)),
                InputControlActivities(SqlInputActivityStore.from_engine(engine)),
                ArtifactActivities(objects, bucket, activities, environment="test"),
                lifecycle=TaskLifecycleActivities(
                    SqlTaskLifecycleStore.from_engine(engine), native
                ),
            )
            for name, ids in targets.items():
                requester = owner if name != "other_tenant" else fixture_subject(ids)
                reviewer = approver if name != "other_tenant" else fixture_subject(ids, "approver")
                for kind in ("approval_task", "input_task"):
                    task = await tasks.create_task(
                        requester,
                        business_key="s8-native-" + uuid4().hex,
                        workspace_id=ids["workspace"],
                        employee_release_id=ids["release"],
                        goal="S8 native scope target",
                        risk_level="high",
                        artifact_id=ids["artifact"],
                        artifact_version=1,
                        expected_checksum=checksum,
                        require_approval=True,
                        approver_principal_id=ids["approver"],
                        reason="S8 real scope fixture",
                        idempotency_key="s8-native-" + uuid4().hex,
                    )
                    ids[kind] = task.id
                    assert (await start.run_once("s8-scope-start")).acknowledged == 1
                    approval_id, _ = await _wait_for_round(engine, task.id, 1)
                    if kind == "approval_task":
                        ids["approval"] = approval_id
                    else:
                        decision = await commands.submit_approval_decision(
                            reviewer,
                            approval_id=approval_id,
                            round=1,
                            command_id=uuid4(),
                            decision_kind="changes_requested",
                            conditions=None,
                            reason="Open a real native input request for S8",
                        )
                        assert decision.phase == "persisted"
                        assert (await updates.run_once("s8-open-input")).acknowledged == 1

                        async def input_open(
                            requester: AuthorizationSubject = requester,
                            task_id: UUID = task.id,
                        ) -> object:
                            rows = await commands.list_input_requests(requester, task_id)
                            return rows and rows[-1].request.close_reason is None

                        await wait_until(
                            input_open, "S8 native Workflow did not open the input request"
                        )
                # A real delivered Artifact is followed by native cancellation and
                # the existing S5 bounded persistence-failure fixture. No projection
                # UPDATE or fake lifecycle acknowledgement creates this target.
                recovery = await tasks.create_task(
                    requester,
                    business_key="s8-recovery-" + uuid4().hex,
                    workspace_id=ids["workspace"],
                    employee_release_id=ids["release"],
                    goal="S8 real compensation recovery scope",
                    risk_level="low",
                    artifact_id=ids["artifact"],
                    artifact_version=1,
                    expected_checksum=checksum,
                    require_approval=False,
                    reason="S8 real compensation prerequisite",
                    idempotency_key="s8-recovery-" + uuid4().hex,
                )
                ids["recovery_task"] = recovery.id
                control.owned_task_id = recovery.id
                control.record_started.clear()
                compensation.owned_task_id = recovery.id
                compensation.failed_calls = 0
                assert (await start.run_once("s8-recovery-start")).acknowledged == 1
                await asyncio.wait_for(control.record_started.wait(), timeout=45)
                handle = native.get_workflow_handle(task_workflow_id(ids["tenant"], recovery.id))
                await handle.cancel()
                await _wait_phase(handle, "compensation_pending")
                recovered = await tasks.get_task(requester, recovery.id)
                assert recovered.execution is not None
                assert recovered.execution.state == "compensation_pending"
                assert recovered.deliverables and compensation.failed_calls == 6
                assert (await handle.describe()).close_time is None
                evidence = await artifacts.create_evidence(
                    requester,
                    workspace_id=ids["workspace"],
                    source_kind="s8_scope_fixture",
                    source="Actual S8 input bytes SHA-256",
                    request_id=None,
                    service_or_model_version=None,
                    data_time=datetime.now(UTC),
                    checksum=checksum,
                    idempotency_key="s8-evidence-" + uuid4().hex,
                )
                ids["evidence"] = evidence.id
            # No dispatcher or Worker mutates business facts during the per-request snapshots.
        async with migration.begin() as connection:
            for key in ("owner_setup", "approver_setup"):
                await connection.execute(
                    text(
                        "UPDATE role_assignments SET status = 'disabled', "
                        "version = version + 1 WHERE id = :id"
                    ),
                    {"id": own[key]},
                )
            for principal in (own["owner"], own["approver"]):
                await grant_role(
                    connection, own, principal, scope_type=scope_type, conditions=conditions
                )
        # Prove there is no active tenant grant hidden in setup. The custom policy is legal.
        for subject in (owner, approver):
            snapshot = await SqlAuthorizationReader.from_engine(engine).load(
                principal_id=subject.principal_id,
                actor_type=ActorType.HUMAN,
                authentication_method=subject.authentication_method,
                tenant_id=subject.tenant_id,
                correlation_id=subject.correlation_id,
                trace_id=subject.trace_id,
            )
            assert snapshot is not None and snapshot.grants
            assert all(grant.scope_type.value != "tenant" for grant in snapshot.grants)
            assert any(
                grant.actions == SCOPE_ACTIONS
                and grant.conditions == conditions
                and grant.scope_type.value == scope_type
                for grant in snapshot.grants
            )
        runtime = InfrastructureRuntime(settings)
        runtime.temporal_client = native
        app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
        async with app.router.lifespan_context(app), AsyncExitStack() as clients:
            clients_by_actor: dict[str, httpx2.AsyncClient] = {}
            for actor, subject in (("owner", owner), ("approver", approver)):
                http = await clients.enter_async_context(
                    httpx2.AsyncClient(
                        transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                    )
                )
                http.cookies.set(
                    settings.session_cookie_name, await _browser_session_token(engine, subject)
                )
                me = await http.get("/api/v1/me")
                assert me.status_code == 200 and me.json()["principal_id"] == str(
                    subject.principal_id
                )
                http.headers.update(
                    {"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": me.json()["csrf_token"]}
                )
                clients_by_actor[actor] = http
            tenants = (own["tenant"], other["tenant"])

            async def request(
                name: str,
                method: str,
                path: str,
                *,
                actor: str = "owner",
                body: dict[str, object] | None = None,
                allowed: bool = True,
                status: int = 200,
            ) -> Any:
                before = await business_snapshot(engine, tenants)
                response = await clients_by_actor[actor].request(
                    method, path, json=body, headers={"Idempotency-Key": "s8-http-" + uuid4().hex}
                )
                after = await business_snapshot(engine, tenants)
                checks.append(
                    {
                        "case": name,
                        "method": method,
                        "status": response.status_code,
                        "allowed": allowed,
                        "business_unchanged": before == after,
                        "before": before,
                        "after": after,
                        "before_sha256": hashlib.sha256(
                            json.dumps(before, sort_keys=True).encode()
                        ).hexdigest(),
                        "after_sha256": hashlib.sha256(
                            json.dumps(after, sort_keys=True).encode()
                        ).hexdigest(),
                    }
                )
                if allowed:
                    assert response.status_code == status, (
                        f"{name}: {response.status_code} {response.text}"
                    )
                else:
                    assert response.status_code in {403, 404}, (
                        f"{name}: {response.status_code} {response.text}"
                    )
                if not allowed or method == "GET":
                    assert after == before, (
                        f"{name}: unauthorized/read request changed business facts"
                    )
                return response

            # Every denied write has a same-shape successful own-scope request.
            own_schedule = await request(
                "own:schedule-create",
                "POST",
                "/api/v1/schedules",
                body=schedule_payload(own, checksum),
                status=201,
            )
            own["schedule"] = UUID(own_schedule.json()["id"])
            own_created_task = await request(
                "own:task-create",
                "POST",
                "/api/v1/tasks",
                body=task_payload(own, checksum),
                status=202,
            )
            assert own_created_task.json()["dispatch_status"] == "pending"
            # Targets are seeded using their formerly authorized creator, not forged completion.
            for name, ids in targets.items():
                if name == "own":
                    continue
                creator = owner if name != "other_tenant" else fixture_subject(ids)
                # The outside bindings must already exist before requesting them as a scoped user.
                # Setup grants apply only around fixture service calls, not HTTP assertions.
                async with migration.begin() as connection:
                    setup = await grant_role(
                        connection, ids, creator.principal_id, scope_type="tenant", conditions={}
                    )
                try:
                    from gridcrew_application import ScheduleService
                    from gridcrew_contracts import ScheduleSpecInput, ScheduleTaskTemplate

                    values = schedule_payload(ids, checksum)
                    service = ScheduleService(
                        authorization,
                        SqlScheduleStore.from_engine(engine),
                        SqlTaskStore.from_engine(engine),
                        environment="test",
                    )
                    setup_binding = await service.create_schedule(
                        creator,
                        business_key=cast(str, values["business_key"]),
                        workspace_id=ids["workspace"],
                        employee_release_id=ids["release"],
                        service_principal_id=ids["service"],
                        spec=ScheduleSpecInput.model_validate(values["spec"]),
                        task_template=ScheduleTaskTemplate.model_validate(values["task_template"]),
                        reason="S8 authorized target setup",
                        idempotency_key="s8-setup-" + uuid4().hex,
                    )
                    ids["schedule"] = setup_binding.id
                finally:
                    async with migration.begin() as connection:
                        await connection.execute(
                            text(
                                "UPDATE role_assignments SET status = 'disabled', "
                                "version = version + 1 WHERE id = :id"
                            ),
                            {"id": setup},
                        )
            await deliver_schedule_creates()
            for ids in targets.values():
                observed_binding = await schedule_store.get_schedule(ids["tenant"], ids["schedule"])
                assert observed_binding is not None
                assert observed_binding.temporal_sync_status == "current"
                description = await native.get_schedule_handle(
                    observed_binding.temporal_schedule_id
                ).describe()
                assert description.schedule.state.paused and description.info.num_actions == 0
            own_receipt: dict[str, UUID] = {}
            for name, ids in targets.items():
                allowed = name == "own" or (name == "sibling" and scope_type == "organization")
                task_id, schedule_id = str(ids["input_task"]), str(ids["schedule"])
                for suffix in ("", "/execution", "/timeline", "/input-requests"):
                    response = await request(
                        f"{name}:task{suffix or '-detail'}",
                        "GET",
                        f"/api/v1/tasks/{task_id}{suffix}",
                        allowed=allowed,
                    )
                    if allowed and suffix == "/timeline":
                        assert response.json()["items"] and response.json()["total"] >= 1
                        event_fields = {
                            "id",
                            "task_id",
                            "chain_sequence",
                            "run_id",
                            "run_generation",
                            "run_sequence",
                            "event_type",
                            "source",
                            "occurred_at",
                            "observed_at",
                        }
                        cursor = None
                        events: list[dict[str, Any]] = []
                        seen_cursors: set[str] = set()
                        while True:
                            page = await request(
                                f"{name}:timeline-page-{len(events)}",
                                "GET",
                                f"/api/v1/tasks/{task_id}/timeline?limit=1"
                                + (f"&cursor={cursor}" if cursor else ""),
                            )
                            data = page.json()
                            assert len(data["items"]) <= 1
                            assert all(set(item) <= event_fields for item in data["items"])
                            events.extend(data["items"])
                            cursor = data["next_cursor"]
                            if not cursor:
                                assert len(events) == data["total"]
                                break
                            assert cursor not in seen_cursors
                            seen_cursors.add(cursor)
                        assert len({event["id"] for event in events}) == len(events)
                        sequences = [event["chain_sequence"] for event in events]
                        assert sequences == sorted(sequences) and len(set(sequences)) == len(
                            sequences
                        )
                        await request(
                            f"{name}:timeline-bad-cursor",
                            "GET",
                            f"/api/v1/tasks/{task_id}/timeline?cursor=invalid!",
                            status=422,
                        )
                        assert seen_cursors
                        await request(
                            f"{name}:timeline-cross-task-cursor",
                            "GET",
                            f"/api/v1/tasks/{ids['approval_task']}/timeline?cursor={next(iter(seen_cursors))}",
                            status=422,
                        )
                for suffix in ("", "/runs", "/sync"):
                    await request(
                        f"{name}:schedule{suffix or '-detail'}",
                        "GET",
                        f"/api/v1/schedules/{schedule_id}{suffix}",
                        allowed=allowed,
                    )
                await request(
                    f"{name}:approval-detail",
                    "GET",
                    f"/api/v1/approvals/{ids['approval']}",
                    actor="approver",
                    allowed=allowed,
                )
                downloaded = await request(
                    f"{name}:artifact-download",
                    "GET",
                    f"/api/v1/artifacts/{ids['artifact']}/versions/1/content",
                    allowed=allowed,
                )
                if allowed:
                    assert (
                        downloaded.content == INPUT_BYTES
                        and hashlib.sha256(downloaded.content).hexdigest() == checksum
                    )
                await request(
                    f"{name}:evidence-detail",
                    "GET",
                    f"/api/v1/evidence/{ids['evidence']}",
                    allowed=allowed,
                )
                detail = await tasks._store.get_task(ids["tenant"], ids["input_task"])
                assert detail is not None and detail.execution is not None
                command_version = detail.execution.chain_sequence
                recovery_detail = await SqlTaskStore.from_engine(engine).get_task(
                    ids["tenant"], ids["recovery_task"]
                )
                assert recovery_detail is not None and recovery_detail.execution is not None
                assert recovery_detail.execution.state == "compensation_pending"
                for operation, suffix, payload, actor in (
                    (
                        "input",
                        "/input-requests/1/revisions",
                        {"values": {"review_context": "Actual scoped positive input"}},
                        "owner",
                    ),
                    (
                        "cancel",
                        "/cancel-requests",
                        {"expected_projection_version": command_version},
                        "owner",
                    ),
                    (
                        "recovery",
                        "/recovery-commands",
                        {
                            "expected_projection_version": recovery_detail.execution.chain_sequence,
                            "action": "resume_compensation",
                        },
                        "owner",
                    ),
                    ("approval", "", {"decision": "approved"}, "approver"),
                ):
                    command_id = uuid4()
                    command_task_id = (
                        str(ids["recovery_task"]) if operation == "recovery" else task_id
                    )
                    path = (
                        f"/api/v1/tasks/{command_task_id}{suffix}"
                        if operation != "approval"
                        else f"/api/v1/approvals/{ids['approval']}/rounds/1/decisions"
                    )
                    await request(
                        f"{name}:{operation}-command",
                        "POST",
                        path,
                        actor=actor,
                        body={
                            **payload,
                            "command_id": str(command_id),
                            "reason": "S8 scoped legal command",
                        },
                        allowed=allowed,
                        status=202,
                    )
                    if allowed and operation == "input":
                        own_receipt[name] = command_id
                        await request(
                            f"{name}:command-receipt",
                            "GET",
                            f"/api/v1/tasks/{task_id}/commands/{command_id}/receipt",
                            allowed=True,
                        )
                if not allowed:
                    await request(
                        f"{name}:task-create",
                        "POST",
                        "/api/v1/tasks",
                        body=task_payload(ids, checksum),
                        allowed=False,
                    )
                    await request(
                        f"{name}:schedule-create",
                        "POST",
                        "/api/v1/schedules",
                        body=schedule_payload(ids, checksum),
                        allowed=False,
                    )
                elif name == "sibling":
                    await request(
                        "sibling:task-create",
                        "POST",
                        "/api/v1/tasks",
                        body=task_payload(ids, checksum),
                        status=202,
                    )
                    await request(
                        "sibling:schedule-create",
                        "POST",
                        "/api/v1/schedules",
                        body=schedule_payload(ids, checksum),
                        status=201,
                    )
            # Lookup an existing real receipt in an outside target, not a nonexistent command ID.
            for name, ids in targets.items():
                if name == "own" or (name == "sibling" and scope_type == "organization"):
                    continue
                async with engine.connect() as connection:
                    command_id = await connection.scalar(
                        text(
                            "SELECT command_id FROM task_commands "
                            "WHERE tenant_id = :tenant AND task_id = :task LIMIT 1"
                        ),
                        {"tenant": ids["tenant"], "task": ids["input_task"]},
                    )
                assert command_id is not None
                await request(
                    f"{name}:existing-command-receipt",
                    "GET",
                    f"/api/v1/tasks/{ids['input_task']}/commands/{command_id}/receipt",
                    allowed=False,
                )
            for path, key, target_key, actor in (
                ("tasks", "id", "input_task", "owner"),
                ("schedules", "id", "schedule", "owner"),
                ("approvals", "id", "approval", "approver"),
                ("artifacts", "id", "artifact", "owner"),
                ("evidence", "id", "evidence", "owner"),
            ):
                listed = await request(
                    f"list:{path}", "GET", f"/api/v1/{path}?limit=100", actor=actor
                )
                visible = {item[key] for item in listed.json()["items"]}
                for name, ids in targets.items():
                    expected = name == "own" or (name == "sibling" and scope_type == "organization")
                    assert (str(ids[target_key]) in visible) == expected, (
                        f"{path} leaked/omitted {name}"
                    )
            for operation in (
                "revisions",
                "enable",
                "pause",
                "resume",
                "trigger",
                "backfills",
                "delete",
            ):
                positive = await request(
                    f"own:schedule-setup-{operation}",
                    "POST",
                    "/api/v1/schedules",
                    body=schedule_payload(own, checksum),
                    status=201,
                )
                for name, ids in targets.items():
                    allowed = name == "own" or (name == "sibling" and scope_type == "organization")
                    # Each positive control has its own binding to avoid command conflicts.
                    if name == "own":
                        binding = positive.json()
                    elif allowed:
                        fresh = await request(
                            f"{name}:schedule-setup-{operation}",
                            "POST",
                            "/api/v1/schedules",
                            body=schedule_payload(ids, checksum),
                            status=201,
                        )
                        binding = fresh.json()
                    else:
                        binding = {"id": str(ids["schedule"]), "version": 1}
                    if allowed:
                        await deliver_schedule_creates()
                        if operation == "pause":
                            # pause requires enabled; use the real state dispatcher,
                            # never an UPDATE of the binding or a fake receipt.
                            await request(
                                f"{name}:enable-before-pause",
                                "POST",
                                f"/api/v1/schedules/{binding['id']}/enable",
                                body={
                                    "expected_version": 1,
                                    "reason": "S8 valid pause prerequisite",
                                },
                                status=202,
                            )
                            batch = await state_dispatch.run_once("s8-pause-prerequisite")
                            assert batch.claimed >= 1 and batch.acknowledged == batch.claimed
                            current = await schedule_store.get_schedule(
                                ids["tenant"], UUID(binding["id"])
                            )
                            assert current is not None and current.status == "enabled"
                            binding["version"] = current.version
                    body: dict[str, object] = {
                        "expected_version": binding["version"],
                        "reason": "S8 legal schedule control",
                    }
                    if operation == "revisions":
                        values = schedule_payload(ids, checksum)
                        body.update(
                            {"spec": values["spec"], "task_template": values["task_template"]}
                        )
                    if operation == "backfills":
                        now = datetime.now(UTC).replace(microsecond=0)
                        body.update(
                            {
                                "start_at": (now - timedelta(seconds=120)).isoformat(),
                                "end_at": (now - timedelta(seconds=60)).isoformat(),
                            }
                        )
                    path = f"/api/v1/schedules/{binding['id']}" + (
                        "" if operation == "delete" else "/" + operation
                    )
                    await request(
                        f"{name}:schedule-{operation}",
                        "DELETE" if operation == "delete" else "POST",
                        path,
                        body=body,
                        allowed=allowed,
                        status=202,
                    )
        print(
            "S8_SCOPE_RESULTS "
            + json.dumps(
                {
                    "database": database,
                    "scope": scope_type,
                    "conditions": conditions,
                    "checks": checks,
                },
                sort_keys=True,
            ),
            flush=True,
        )
    finally:
        write_private_json(
            evidence_path,
            {
                "schema_version": 1,
                "kind": "independent_real_scope_route_checks",
                "database": database,
                "bucket": bucket,
                "namespace": settings.temporal_namespace,
                "scope": scope_type,
                "conditions": conditions,
                "checks": checks,
                "execution_completion_claimed": False,
            },
        )
        # Do not erase failed facts/logs. The owning source controller retains and
        # eventually cleans this DB/bucket/namespace with the complete source.
        if runtime is not None:
            await runtime.close()
        await engine.dispose()
        await migration.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("scope_type", ["workspace", "organization"])
@pytest.mark.parametrize("conditions", [{}, {"tenant": "actor"}], ids=["empty", "tenant-actor"])
async def test_real_scoped_evidence_creation(
    monkeypatch: pytest.MonkeyPatch,
    scope_type: str,
    conditions: dict[str, object],
    pytestconfig: pytest.Config,
    tmp_path: Path,
) -> None:
    """Real HTTP writes with scoped humans and an independent tenant-level service.

    No Worker, Workflow or new infrastructure is needed for declared Evidence.
    This tests persisted authorization, not Evidence verification or delivery.
    """
    database, migration_url, application_url = await owned_database()
    issuer = os.environ["GRIDCREW_TEST_KEYCLOAK_URL"].rstrip("/") + "/realms/gridcrew-local"
    # Earlier Workflow tests can outlive an environment-minted bearer. Obtain a
    # fresh real short-lived credential for this parameter, never relax expiry.
    token = await asyncio.to_thread(
        service_access_token,
        {
            "GRIDCREW_OIDC_ISSUER": issuer,
            "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET": os.environ[
                "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET"
            ],
        },
        allow_existing=False,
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
        # Existing owned bucket; the Evidence route neither reads nor writes S3.
        s3_bucket=os.environ["GRIDCREW_S3_BUCKET"],
        oidc_issuer=issuer,
        oidc_authorization_endpoint=issuer + "/protocol/openid-connect/auth",
        oidc_token_endpoint=issuer + "/protocol/openid-connect/token",
        oidc_jwks_uri=issuer + "/protocol/openid-connect/certs",
        oidc_client_secret=SecretStr(os.environ["GRIDCREW_OIDC_CLIENT_SECRET"]),
        api_public_base_url="http://127.0.0.1:8000",
    )
    checks: list[dict[str, object]] = []
    runtime: InfrastructureRuntime | None = None
    result_file = pytestconfig.getoption("m2_result_file", default=None)
    media = result_file.parent if isinstance(result_file, Path) else tmp_path
    label = result_file.stem if isinstance(result_file, Path) else "standalone"
    condition_id = "tenant-actor" if conditions else "empty"
    evidence_path = media / f"{label}-{scope_type}-{condition_id}.evidence-scope.json"
    assert not evidence_path.exists()
    try:
        own, checksum = await _seed_task_source(migration)
        other, other_checksum = await _seed_task_source(migration)
        assert checksum == other_checksum == hashlib.sha256(INPUT_BYTES).hexdigest()
        sibling = await clone_source(migration, own, same_organization=True)
        outside = await clone_source(migration, own, same_organization=False)
        async with migration.begin() as connection:
            # The release fixture includes a baseline workspace member role.
            # Disable only this synthetic owner's prior grants so the matrix
            # genuinely proves each exact empty/tenant-only custom policy.
            await connection.execute(
                text(
                    "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                    "WHERE tenant_id = :tenant AND principal_id = :owner AND status = 'active'"
                ),
                {"tenant": own["tenant"], "owner": own["owner"]},
            )
            await grant_role(
                connection,
                own,
                own["owner"],
                scope_type=scope_type,
                conditions=conditions,
                actions=("evidence:create",),
            )
            await add_principal(connection, own, "tenant_evidence_service", service=True)
            await grant_role(
                connection,
                own,
                own["tenant_evidence_service"],
                scope_type="tenant",
                conditions={},
                actions=("evidence:create",),
            )
            await connection.execute(
                text(
                    "INSERT INTO external_identities (id, issuer, subject, principal_id) "
                    "VALUES (:id, :issuer, :subject, :principal)"
                ),
                {
                    "id": uuid4(),
                    "issuer": issuer,
                    # Mapping only: the API still verifies the real token signature,
                    # issuer and audience before resolving this enabled service.
                    "subject": jwt_subject(token),
                    "principal": own["tenant_evidence_service"],
                },
            )
        owner = await _real_oidc_subject(migration, engine, settings, own)
        grants = await SqlAuthorizationReader.from_engine(engine).load(
            principal_id=owner.principal_id,
            actor_type=ActorType.HUMAN,
            authentication_method=owner.authentication_method,
            tenant_id=owner.tenant_id,
            correlation_id=owner.correlation_id,
            trace_id=owner.trace_id,
        )
        assert grants is not None and len(grants.grants) == 1
        assert grants.grants[0].scope_type.value == scope_type
        assert grants.grants[0].conditions == conditions
        assert grants.grants[0].actions == ("evidence:create",)
        runtime = InfrastructureRuntime(settings)
        app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
        async with app.router.lifespan_context(app), AsyncExitStack() as clients:
            scoped_http = await clients.enter_async_context(
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
                )
            )
            scoped_http.cookies.set(
                settings.session_cookie_name, await _browser_session_token(engine, owner)
            )
            scoped_me = await scoped_http.get("/api/v1/me")
            assert scoped_me.status_code == 200
            assert scoped_me.json()["principal_id"] == str(own["owner"])
            scoped_http.headers.update(
                {"Origin": "http://127.0.0.1:5173", "X-CSRF-Token": scoped_me.json()["csrf_token"]}
            )
            tenant_http = await clients.enter_async_context(
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    base_url="http://127.0.0.1:8000",
                    headers={
                        "Authorization": "Bearer " + token,
                        "X-GridCrew-Tenant-Id": str(own["tenant"]),
                    },
                )
            )
            # /me is browser-only. This published endpoint authenticates either
            # browser or service and exposes the trusted assignment candidates.
            tenant_scope = await tenant_http.get("/api/v1/me/authorization-scope")
            assert tenant_scope.status_code == 200, tenant_scope.text
            assert tenant_scope.json()["tenant_id"] == str(own["tenant"])
            assert tenant_scope.json()["action_candidates"] == ["evidence:create"]

            async def create(
                name: str,
                workspace: UUID | None,
                *,
                allowed: bool,
                tenant_actor: bool = False,
            ) -> None:
                before = await business_snapshot(engine, (own["tenant"], other["tenant"]))
                http = tenant_http if tenant_actor else scoped_http
                response = await http.post(
                    "/api/v1/evidence",
                    json=evidence_payload(workspace, checksum),
                    headers={"Idempotency-Key": "s8-evidence-http-" + uuid4().hex},
                )
                after = await business_snapshot(engine, (own["tenant"], other["tenant"]))
                checks.append(
                    {
                        "case": name,
                        "method": "POST",
                        "path": "/api/v1/evidence",
                        "status": response.status_code,
                        "allowed": allowed,
                        "business_unchanged": before == after,
                        "before": before,
                        "after": after,
                    }
                )
                if allowed:
                    assert response.status_code == 201, (
                        f"{name}: {response.status_code} {response.text}"
                    )
                    assert after != before, f"{name}: successful creation has no persisted facts"
                    data = response.json()
                    assert data["tenant_id"] == str(own["tenant"])
                    assert data["workspace_id"] == (str(workspace) if workspace else None)
                    assert data["actor_id"] == str(
                        own["tenant_evidence_service"] if tenant_actor else own["owner"]
                    )
                    assert data["verification_status"] == "unverified"
                    assert data["checksum"] == checksum
                    if workspace is None:
                        assert data["organization_id"] is None
                else:
                    assert response.status_code in {403, 404}, (
                        f"{name}: {response.status_code} {response.text}"
                    )
                    assert after == before, f"{name}: refused create changed business facts"

            # First prove both the scoped payload and the tenant-level payload are
            # valid through real authenticated 201 responses, never 409/422.
            await create("own:evidence-create", own["workspace"], allowed=True)
            await create("tenant:evidence-create", None, allowed=True, tenant_actor=True)
            await create(
                "sibling:evidence-create",
                sibling["workspace"],
                allowed=scope_type == "organization",
            )
            await create("outside:evidence-create", outside["workspace"], allowed=False)
            await create("other_tenant:evidence-create", other["workspace"], allowed=False)
            await create("unscoped:evidence-create", None, allowed=False)
    finally:
        write_private_json(
            evidence_path,
            {
                "schema_version": 1,
                "kind": "independent_real_evidence_creation_scope_checks",
                "database": database,
                "scope": scope_type,
                "conditions": conditions,
                "checks": checks,
                "new_infrastructure_created": False,
                "execution_completion_claimed": False,
            },
        )
        if runtime is not None:
            await runtime.close()
        await engine.dispose()
        await migration.dispose()
