"""Prepared foreground M3 roles; default review stays offline and reads no model keys.

Actual use requires approval of the original minimum-execution proposal. This
runner never changes approval, IAM, infrastructure, schema, funding or model flags.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import socket
import stat
from collections.abc import Callable, Iterator
from contextlib import AbstractAsyncContextManager, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import uvicorn
from gridcrew_api.reference_app import prepared_reference_app
from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_config import Settings
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_gateway import OPENAI_MODELS
from gridcrew_contracts.model_calibration import (
    CALIBRATION_QUEUE,
    CALIBRATION_WORKFLOW,
    CalibrationPlan,
    CalibrationRunResult,
    CalibrationTask,
    calibration_identity,
    calibration_workflow_id,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_persistence.model_calibration import budget_operation_id
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.worker_health import has_recent_native_poller, probe_owned_pollers
from gridcrew_worker_agent.model_calibration import CalibrationRuntime, calibration_runtime
from gridcrew_worker_agent.reference_main import (
    prepared_reference_account_access,
    prepared_reference_agent_worker,
)
from gridcrew_worker_agent.reference_startup import (
    ReferenceAgentStartupBindings,
    load_reference_agent_bindings,
)
from gridcrew_worker_artifact.main import run_worker as run_artifact
from gridcrew_worker_artifact.reference_startup import load_reference_delivery_bindings
from gridcrew_worker_tool.main import run_worker as run_tool
from gridcrew_worker_tool.reference_startup import load_reference_capability_bindings
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client, WorkflowExecutionStatus

from scripts import m3_calibration_bindings as bindings
from scripts.m3_calibration_package import (
    CalibrationPackageStopped,
    executor_reference,
    reference_selection,
)
from scripts.m3_database_support import ROOT, write_private
from scripts.m3_local_otlp import LocalOtlpSession, local_otlp
from scripts.m3_reference_runtime_package import (
    ROLES,
    ReferenceRuntimePackage,
    Role,
    load,
    prepare,
    service_settings,
)
from scripts.run_m3_calibration import prerequisites
from scripts.serve_m3_application import observe as observe_infrastructure

AgentMode = Literal["business", "model-off", "calibration"]


def private_record(pack: ReferenceRuntimePackage, name: str, value: dict[str, Any]) -> None:
    write_private(pack.directory / name, json.dumps(value, indent=2) + "\n")


@contextmanager
def role_lock(pack: ReferenceRuntimePackage, role: Role) -> Iterator[None]:
    if role not in ROLES:
        raise CalibrationPackageStopped("one_explicit_runtime_role_required")
    descriptor = os.open(
        pack.directory / f"{role}.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise CalibrationPackageStopped("private_owned_role_lock_required")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CalibrationPackageStopped("this_runtime_role_is_already_running") from None
        yield
    finally:
        os.close(descriptor)


def bootstrap_reference(pack: ReferenceRuntimePackage, target_key: str) -> tuple[Path, str]:
    """Each single-target OpenAI probe uses that model's frozen reference."""
    primary = pack.calibration.plan["target_keys"][0]
    return reference_selection(target_key if target_key in OPENAI_MODELS else primary)


def bootstrap_plans(
    pack: ReferenceRuntimePackage,
    configured: ReferenceAgentStartupBindings,
    executor_id: UUID,
) -> tuple[CalibrationPlan, ...]:
    base, refs = pack.calibration, pack.calibration.funding.intent.references
    inventory = configured.cognition.inventory
    if (
        inventory.tenant_id != UUID(base.plan["tenant_id"])
        or not inventory.calls_enabled
        or not inventory.authorized_configuration
        or configured.cognition.collector.principal_id != UUID(refs["collector_principal_id"])
    ):
        raise CalibrationPackageStopped("explicit_enabled_same_inventory_and_collector_required")
    created = datetime.now(UTC)
    if list(inventory.target_keys) != base.plan["target_keys"]:
        raise CalibrationPackageStopped("configured_targets_differ_from_prepared_plan")
    plans = []
    for key in inventory.target_keys:
        run = calibration_identity(UUID(pack.plan["run_request_id"]), key)
        plans.append(
            CalibrationPlan(
                run_id=run,
                tenant_id=inventory.tenant_id,
                organization_id=UUID(base.plan["organization_id"]),
                workspace_id=UUID(base.plan["workspace_id"]),
                requester_principal_id=UUID(refs["requester_principal_id"]),
                executor_principal_id=executor_id,
                collector_principal_id=configured.cognition.collector.principal_id,
                tasks=(
                    CalibrationTask(
                        task_id=calibration_identity(run, key),
                        employee_release_id=UUID(refs["associated_release"]["id"]),
                        target=ModelTargetDescriptor.model_validate(inventory.descriptor_data(key)),
                    ),
                ),
                created_at=created,
                expires_at=created + timedelta(seconds=900),
                reference_price_checksum=bootstrap_reference(pack, key)[1],
            )
        )
    return tuple(plans)


async def require_diagnostic_queue_available(client: Client, finished: set[str]) -> None:
    for kind in (TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY):
        response = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace,
                task_queue=TaskQueue(name=CALIBRATION_QUEUE),
                task_queue_type=kind,
            ),
            timeout=timedelta(seconds=3),
        )
        if any(
            poller.identity not in finished
            and has_recent_native_poller(response, identity=poller.identity)
            for poller in response.pollers
        ):
            raise CalibrationPackageStopped("another_diagnostic_poller_is_still_recent")


async def drive_target(
    pack: ReferenceRuntimePackage,
    configured: ReferenceAgentStartupBindings,
    runtime: CalibrationRuntime,
    client: Client,
) -> UUID:
    plan = runtime.plan
    expected = calibration_workflow_id(plan.tenant_id, plan.run_id)
    name = "bootstrap-" + plan.tasks[0].target.target_key
    handle = None
    native_closed = False
    async with asyncio.timeout(680), runtime.worker(client):
        ready = False
        for _ in range(10):
            async with asyncio.timeout(5):
                ready = await probe_owned_pollers(
                    client,
                    (
                        (CALIBRATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                        (CALIBRATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                    ),
                )
            if ready:
                break
            await asyncio.sleep(0.2)
        if not ready:
            raise CalibrationPackageStopped("owned_diagnostic_pollers_not_ready")
        private_record(
            pack,
            name + ".attempt.json",
            {
                "run_id": str(plan.run_id),
                "plan_checksum": plan.checksum,
                "workflow_id": expected,
                "automatic_retry": False,
            },
        )
        try:
            if await runtime.launch(client) != expected:
                raise CalibrationPackageStopped("original_bootstrap_workflow_identity_changed")
            current = client.get_workflow_handle(expected, result_type=CalibrationRunResult)
            actual = await current.describe(rpc_timeout=timedelta(seconds=5))
            if (actual.id, actual.namespace, actual.workflow_type, actual.task_queue) != (
                expected,
                client.namespace,
                CALIBRATION_WORKFLOW,
                CALIBRATION_QUEUE,
            ) or not actual.run_id:
                raise CalibrationPackageStopped("original_bootstrap_native_identity_changed")
            handle = client.get_workflow_handle(
                expected, run_id=actual.run_id, result_type=CalibrationRunResult
            )
            result = await handle.result()
            closed = await handle.describe(rpc_timeout=timedelta(seconds=5))
            native_closed = (
                closed.run_id == actual.run_id
                and closed.status == WorkflowExecutionStatus.COMPLETED
            )
            history = await handle.fetch_history(rpc_timeout=timedelta(seconds=5))
            raw = history.to_json()
            if len(raw.encode()) > 8 * 1024 * 1024:
                raise CalibrationPackageStopped("bounded_bootstrap_history_required")
            write_private(pack.directory / (name + ".history.json"), raw + "\n")
            write_private(
                pack.directory / (name + ".result.json"), result.model_dump_json(indent=2) + "\n"
            )
            if (
                not native_closed
                or result.run_id != plan.run_id
                or len(result.results) != 1
                or result.results[0].task_id != plan.tasks[0].task_id
                or result.results[0].stop_reason != "framing_unverified"
                or len(result.results[0].observations) != 1
                or result.results[0].observations[0].probe.number != 1
            ):
                raise CalibrationPackageStopped("one_known_first_reply_required_no_automatic_retry")
            calculation = await runtime.store.ledger.record_test_cost(
                plan.tenant_id, budget_operation_id(plan, plan.tasks[0].task_id), plan.checksum
            )
            private_record(
                pack,
                name + ".test-cost.json",
                {
                    "reservation_id": str(calculation.id),
                    "state": calculation.state,
                    "basis": "observed_totals_times_pinned_public_reference",
                    "metering_status": "unverified",
                    "actual_cost_status": "unknown",
                },
            )
            identity = await prepared_reference_account_access(configured, runtime, enabled=True)
            private_record(
                pack,
                name + ".access.json",
                {
                    "evidence_id": str(identity),
                    "workflow_id": expected,
                    "native_run_id": actual.run_id,
                    "history_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                    "metering_status": "unverified",
                    "actual_cost_status": "unknown",
                    "hold_released": calculation.state == "settled",
                    "test_calculation_recorded": True,
                },
            )
        except BaseException:
            if handle is not None and not native_closed:
                try:
                    await asyncio.shield(handle.cancel(rpc_timeout=timedelta(seconds=3)))
                except Exception as error:
                    private_record(
                        pack,
                        name + ".cancel-unknown-" + uuid4().hex + ".json",
                        {
                            "error_type": type(error).__name__,
                            "terminal_state_confirmed": False,
                        },
                    )
            raise
    return identity


async def _calibrated_bindings(
    pack: ReferenceRuntimePackage,
    settings: Settings,
    connected_client_observer: Callable[[str, str], None] | None,
) -> ReferenceAgentStartupBindings:
    if (pack.directory / "agent-attempt.json").exists() or (
        pack.directory / "agent-attempt.json"
    ).is_symlink():
        raise CalibrationPackageStopped("read_original_attempt_only_no_reload_or_resend")
    observed = await prerequisites(pack.calibration)
    if observed["missing"]:
        raise CalibrationPackageStopped("original_runtime_prerequisites_incomplete")
    reference = executor_reference(pack.calibration)
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    try:
        executor, collector = await bindings.bind_services(pack.calibration, reference, engine)
        configured = await load_reference_agent_bindings(settings, enabled=True)
        if collector != configured.cognition.collector:
            # Subjects contain source fingerprints from their original resolver; compare
            # the stable authority rather than permitting another collector principal.
            if (
                collector.principal_id,
                collector.tenant_id,
                collector.actor_type,
                collector.authentication_method,
            ) != (
                configured.cognition.collector.principal_id,
                configured.cognition.collector.tenant_id,
                configured.cognition.collector.actor_type,
                configured.cognition.collector.authentication_method,
            ):
                raise CalibrationPackageStopped("original_model_collector_binding_changed")
        plans = bootstrap_plans(pack, configured, executor.principal_id)
        load(pack.directory / "plan.json")
        private_record(
            pack,
            "agent-attempt.json",
            {
                "package_checksum": pack.checksum,
                "binding_id": str(configured.cognition.inventory.binding_id),
                "plans": [p.model_dump(mode="json") for p in plans],
                "automatic_retry": False,
            },
        )
        blobs, _ = await bindings.private_store(pack.calibration)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        authorization = bindings.authorization(engine)
        finished: set[str] = set()
        async with asyncio.timeout(900):
            for plan in plans:
                client = await Client.connect(
                    settings.temporal_address,
                    namespace=settings.temporal_namespace,
                    runtime=safe_temporal_runtime(),
                    identity="gridcrew-m3-calibration:" + plan.run_id.hex,
                    data_converter=DATA_CONVERTER,
                )
                capture = installed_m1_capture()
                if capture is not None:
                    capture.runtime_client_identity(client.identity, client.namespace)
                if connected_client_observer is not None:
                    connected_client_observer(client.identity, client.namespace)
                await require_diagnostic_queue_available(client, finished)
                runtime = calibration_runtime(
                    client=client,
                    plan=plan,
                    inventory=configured.cognition.inventory,
                    authorization=authorization,
                    executor=executor,
                    collector=collector,
                    sessions=sessions,
                    blobs=blobs,
                    reference_path=bootstrap_reference(pack, plan.tasks[0].target.target_key)[0],
                    environment="development",
                    switch=CalibrationSwitch(True, plan.run_id, plan.checksum),
                    test_costs_enabled=True,
                )
                await drive_target(pack, configured, runtime, client)
                finished.add(client.identity)
        return configured
    finally:
        await engine.dispose()


async def run_agent(
    pack: ReferenceRuntimePackage,
    *,
    mode: AgentMode = "business",
    worker_scope: Callable[[ReferenceAgentStartupBindings], AbstractAsyncContextManager[None]]
    | None = None,
    connected_client_observer: Callable[[str, str], None] | None = None,
) -> None:
    load(pack.directory / "plan.json")
    settings = service_settings(pack, "agent")
    if mode == "calibration":
        configured = await _calibrated_bindings(pack, settings, connected_client_observer)
    elif mode in {"business", "model-off"}:
        configured = await load_reference_agent_bindings(
            settings, enabled=True, models_off=mode == "model-off"
        )
    else:
        raise CalibrationPackageStopped("unknown_agent_startup_mode")
    if (
        mode == "business"
        and settings.m3_formal_first_business_approval
        and not configured.cognition.inventory.calls_enabled
    ):
        raise CalibrationPackageStopped("formal_first_business_requires_enabled_model_calls")
    load(pack.directory / "plan.json")
    async with worker_scope(configured) if worker_scope is not None else nullcontext():
        await prepared_reference_agent_worker(settings, configured=configured, enabled=True)


async def run_role(
    pack: ReferenceRuntimePackage, role: Role, *, agent_mode: AgentMode = "business"
) -> None:
    settings = service_settings(pack, role)
    if role == "agent":
        await run_agent(pack, mode=agent_mode)
    elif role == "tool":
        value = await load_reference_capability_bindings(settings, enabled=True)
        load(pack.directory / "plan.json")
        await run_tool(settings, bindings=value)
    elif role == "artifact":
        delivery = await load_reference_delivery_bindings(settings, enabled=True)
        load(pack.directory / "plan.json")
        await run_artifact(settings, delivery_bindings=delivery)
    else:
        port = pack.calibration.funding.intent.application.infrastructure.plan["ports"]["api"]
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # An existing API keeps its port. This runner does not stop or replace it.
            listener.bind(("127.0.0.1", port))
            app = prepared_reference_app(settings, enabled=True)
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                workers=1,
                access_log=False,
                server_header=False,
                log_config=str(
                    ROOT
                    / "packages/py/observability/src/gridcrew_observability/uvicorn_logging.json"
                ),
            )
            server = uvicorn.Server(config)
            await server.serve(sockets=[listener])
            if not server.started:
                raise CalibrationPackageStopped("prepared_api_startup_did_not_complete")


def execute(
    pack: ReferenceRuntimePackage,
    role: Role,
    *,
    enabled: bool = False,
    agent_mode: AgentMode = "business",
) -> None:
    if enabled is not True or role not in ROLES:
        raise CalibrationPackageStopped("explicit_prepared_runtime_role_required")
    if role != "agent" and agent_mode != "business":
        raise CalibrationPackageStopped("agent_mode_requires_agent_role")
    with role_lock(pack, role):
        telemetry: LocalOtlpSession | None = None
        result: dict[str, Any] = {
            "role": role,
            "package_checksum": pack.checksum,
            "status": "failed",
            "started_at": datetime.now(UTC).isoformat(),
            "m3_acceptance_claimed": False,
        }
        if role == "agent":
            result["agent_mode"] = agent_mode
        try:
            load(pack.directory / "plan.json")
            observe_infrastructure(pack.calibration.funding.intent.application)
            load(pack.directory / "plan.json")
            with local_otlp(pack.directory, role, enabled=True) as telemetry:
                asyncio.run(run_role(pack, role, agent_mode=agent_mode))
            result["status"] = "foreground_role_stopped"
        except BaseException as error:
            result["error_type"] = type(error).__name__
            if isinstance(error, CalibrationPackageStopped):
                result["stop_code"] = error.code
            raise
        finally:
            if telemetry is not None:
                result["telemetry_capture"] = telemetry.summary()
            result["finished_at"] = datetime.now(UTC).isoformat()
            private_record(pack, role + "-execution-" + uuid4().hex + ".json", result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--calibration-preflight", type=Path)
    parser.add_argument("--connector-targets", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--health-base-port", type=int, default=39101)
    parser.add_argument("--run-role", choices=ROLES)
    parser.add_argument(
        "--agent-mode",
        choices=("business", "model-off", "calibration"),
        help="Ordinary startup makes no probes. Select model-off to run without credentials.",
    )
    args = parser.parse_args()
    if args.agent_mode and args.run_role != "agent":
        parser.error("--agent-mode requires --run-role agent")
    try:
        inputs = (args.calibration_preflight, args.connector_targets, args.output)
        if all(inputs) and not args.plan and not args.run_role:
            prepare(*inputs, health_base_port=args.health_base_port)
            print("M3 runtime references prepared offline; no provider keys or services accessed.")
        elif args.plan and not any(inputs):
            pack = load(args.plan)
            if args.run_role:
                execute(
                    pack,
                    cast(Role, args.run_role),
                    enabled=True,
                    agent_mode=cast(AgentMode, args.agent_mode or "business"),
                )
            else:
                print("M3 runtime package reviewed offline; no provider keys or services accessed.")
        else:
            parser.error("prepare with explicit references/output, or select one existing plan")
    except Exception as error:
        print(f"M3 prepared runtime stopped ({type(error).__name__}); inspect private records.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
