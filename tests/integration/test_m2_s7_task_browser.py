"""S7 real OIDC browser task creation, native Run, bytes and Evidence closure."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    ExecutionFactService,
    TaskService,
    TemporalDispatchService,
    task_workflow_id,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import TaskWorkflowResult
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlExecutionFactStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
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
)
from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from scripts.m2_verification_results import playwright_result
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    _database_urls,
    _real_oidc_subject,
    _seed_task_source,
)

ROOT = Path(__file__).resolve().parents[2]


async def _browser(spec: str, values: dict[str, str]) -> None:
    directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-s7-browser-"))
    output_dir = directory / "artifacts"
    process = await asyncio.create_subprocess_exec(
        str(ROOT / "apps/web/node_modules/.bin/playwright"),
        "test",
        "-c",
        "playwright.config.ts",
        spec,
        "--workers=1",
        "--retries=0",
        "--forbid-only",
        "--fail-on-flaky-tests",
        "--reporter=json",
        "--output",
        str(output_dir),
        cwd=ROOT,
        env={**os.environ, **values, "CI": "1"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=180)
    except TimeoutError:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.wait()
        raise AssertionError(f"S7 browser gate timed out; private media {directory}") from None
    json_path = directory / "playwright.json"
    error_path = directory / "playwright.stderr.log"
    for path, content in ((json_path, stdout), (error_path, stderr)):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
    if process.returncode:
        raise AssertionError(f"S7 browser gate failed; private media {directory}")
    result = playwright_result(json_path, [spec])
    assert result["passed"] == 1
    print(f"S7 {spec}: 1 actual browser pass, zero skip/unexpected/retry", flush=True)


@pytest.mark.integration
async def test_real_task_browser_creates_then_reads_verified_delivery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    endpoint = os.environ.get("GRIDCREW_TEST_S3_ENDPOINT")
    access_key = os.environ.get("GRIDCREW_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("GRIDCREW_TEST_S3_SECRET_KEY")
    keycloak_url = os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL")
    client_secret = os.environ.get("GRIDCREW_OIDC_CLIENT_SECRET")
    if not all((endpoint, access_key, secret_key, keycloak_url, client_secret)):
        pytest.fail("S7 browser gate requires owned PostgreSQL, S3 and real OIDC settings")
    assert endpoint is not None
    assert access_key is not None
    assert secret_key is not None
    assert keycloak_url is not None
    assert client_secret is not None
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    bucket = f"gridcrew-m2-s7-{uuid4().hex}"
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=endpoint,
        s3_access_key=SecretStr(access_key),
        s3_secret_key=SecretStr(secret_key),
        s3_bucket=bucket,
    )
    object_store = S3ObjectStore(settings)
    await asyncio.to_thread(object_store.ensure_bucket)
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None
    runtime: InfrastructureRuntime | None = None
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        async with migration_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) "
                    "SELECT :assignment, :tenant, :owner, r.id, 'organization', "
                    ":organization, NULL, 'active', 1, :system, :system "
                    "FROM access_roles r WHERE r.tenant_id = :tenant "
                    "AND r.business_key = 'member'"
                ),
                {**ids, "assignment": uuid4()},
            )
        source_key = f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt"
        await asyncio.to_thread(
            object_store.put_bytes,
            source_key,
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        owner = await _real_oidc_subject(migration_engine, application_engine, settings, ids)
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        releases = ExecutionFactService(
            authorization,
            SqlExecutionFactStore.from_engine(application_engine),
            environment="test",
        )
        visible_releases = await releases.list_employee_releases(owner, limit=50, cursor=None)
        assert ids["release"] in {release.id for release in visible_releases.items}
        issuer = f"{keycloak_url.rstrip('/')}/realms/gridcrew-local"
        api_settings = settings.model_copy(
            update={
                "oidc_issuer": issuer,
                "oidc_authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
                "oidc_token_endpoint": f"{issuer}/protocol/openid-connect/token",
                "oidc_jwks_uri": f"{issuer}/protocol/openid-connect/certs",
                "oidc_end_session_endpoint": f"{issuer}/protocol/openid-connect/logout",
                "oidc_client_secret": SecretStr(client_secret),
                "api_public_base_url": "http://127.0.0.1:8000",
            }
        )
        runtime = InfrastructureRuntime(api_settings)
        app = create_app(api_settings, runtime_override=cast(ApiRuntime, runtime))
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=8000, log_level="warning", access_log=False)
        )
        server_task = asyncio.create_task(server.serve())
        for _ in range(200):
            if server.started:
                break
            if server_task.done():
                raise AssertionError("S7 browser API server exited during startup")
            await asyncio.sleep(0.05)
        assert server.started

        business_key = f"s7-browser-{uuid4().hex}"
        browser_values = {
            "GRIDCREW_E2E_M2_S7_BUSINESS_KEY": business_key,
            "GRIDCREW_E2E_M2_S7_WORKSPACE_ID": str(ids["workspace"]),
            "GRIDCREW_E2E_M2_S7_EMPLOYEE_ID": str(ids["employee"]),
            "GRIDCREW_E2E_M2_S7_RELEASE_ID": str(ids["release"]),
            "GRIDCREW_E2E_M2_S7_ARTIFACT_ID": str(ids["artifact"]),
            "GRIDCREW_E2E_M2_S7_CHECKSUM": checksum,
            "GRIDCREW_PLAYWRIGHT_CHANNEL": "chrome",
        }
        await _browser(
            "m2-s7-task-create.spec.ts",
            {**browser_values, "GRIDCREW_E2E_M2_S7_CREATE": "true"},
        )
        async with migration_engine.connect() as connection:
            task_ids = (
                (
                    await connection.execute(
                        text(
                            "SELECT id FROM tasks WHERE tenant_id = :tenant AND business_key = :key"
                        ),
                        {"tenant": ids["tenant"], "key": business_key},
                    )
                )
                .scalars()
                .all()
            )
        assert len(task_ids) == 1
        task_id = UUID(str(task_ids[0]))
        tasks = TaskService(
            authorization, SqlTaskStore.from_engine(application_engine), environment="test"
        )
        created = await tasks.get_task(owner, task_id)
        assert created.dispatch_status == "pending" and created.execution is None

        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER,
            download_dest_dir=str(ROOT / ".tools/temporal-test-server"),
        ) as environment:
            activity_store = SqlTaskActivityStore.from_engine(application_engine)
            controls = TaskControlActivities(
                activity_store, SqlTaskCompensationStore.from_engine(application_engine)
            )
            artifacts = ArtifactActivities(object_store, bucket, activity_store, environment="test")
            async with AsyncExitStack() as workers:
                await workers.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        workflows=[DigitalEmployeeTaskWorkflow],
                    )
                )
                await workers.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_CONTROL_TASK_QUEUE,
                        activities=[
                            controls.prepare_task,
                            controls.record_result,
                            controls.compensate_result,
                            controls.mark_compensation_pending,
                        ],
                    )
                )
                await workers.enter_async_context(
                    Worker(
                        environment.client,
                        task_queue=TASK_ARTIFACT_TASK_QUEUE,
                        activities=[artifacts.inspect_task_artifact],
                    )
                )
                dispatcher = TemporalDispatchService(
                    authorization,
                    SqlTemporalDispatchStore.from_engine(application_engine),
                    TemporalTaskClient(environment.client),
                    environment="test",
                )
                with environment.auto_time_skipping_disabled():
                    dispatch = await dispatcher.run_once("m2-s7-browser-dispatch")
                    assert dispatch.acknowledged == 1
                    handle = environment.client.get_workflow_handle(
                        task_workflow_id(ids["tenant"], task_id), result_type=TaskWorkflowResult
                    )
                    result = await asyncio.wait_for(handle.result(), timeout=30)
                    history = await handle.fetch_history()
                    assert await dispatcher.reconcile_closed() == 1
                assert history.events[-1].event_type == EventType.Value(
                    "EVENT_TYPE_WORKFLOW_EXECUTION_COMPLETED"
                )
                await Replayer(
                    workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
                ).replay_workflow(history)

        closed = await tasks.get_task(owner, task_id)
        assert closed.execution is not None and closed.execution.state == "completed"
        assert len(closed.deliverables) == 1
        deliverable = closed.deliverables[0]
        assert deliverable.checksum == result.output_checksum
        assert deliverable.evidence_id == result.evidence_id
        artifact_service = ArtifactService(
            authorization,
            SqlArtifactStore.from_engine(application_engine),
            object_store,
            environment="test",
            max_upload_bytes=settings.artifact_max_upload_bytes,
        )
        downloaded = await artifact_service.download(owner, deliverable.artifact_id, 1)
        assert hashlib.sha256(downloaded.content).hexdigest() == result.output_checksum
        assert json.loads(downloaded.content)["source_checksum"] == checksum
        await _browser(
            "m2-s7-task-result.spec.ts",
            {
                **browser_values,
                "GRIDCREW_E2E_M2_S7_RESULT": "true",
                "GRIDCREW_E2E_M2_S7_TASK_ID": str(task_id),
                "GRIDCREW_E2E_M2_S7_OUTPUT_CHECKSUM": result.output_checksum,
            },
        )
    finally:
        if server is not None:
            server.should_exit = True
        if server_task is not None:
            await server_task
        if runtime is not None:
            await runtime.close()
        await application_engine.dispose()
        await migration_engine.dispose()
