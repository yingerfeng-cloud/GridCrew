"""Explicit one-process diagnostic runner; default review does no I/O and never enables models."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2 as httpx
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_contracts.model_calibration import (
    CALIBRATION_QUEUE,
    CALIBRATION_WORKFLOW,
    CalibrationPlan,
    CalibrationRunResult,
    calibration_workflow_id,
)
from gridcrew_persistence.model_calibration_admission import CalibrationAuthority
from gridcrew_persistence.model_calibration_models import ModelCalibrationRun, ModelCalibrationSend
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from gridcrew_worker_agent.model_calibration import CalibrationRuntime, calibration_runtime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client

from scripts import m3_calibration_bindings as bindings
from scripts import m3_funding_database as funding_database
from scripts.m3_application_support import canonical, checksum, private_json
from scripts.m3_calibration_package import (
    CalibrationPackage,
    CalibrationPackageStopped,
    MaterializedCalibration,
    executor_reference,
    load,
    materialize,
    model_settings,
    prepare,
    reference_selection,
    service_settings,
)
from scripts.m3_database_support import write_private
from scripts.m3_executor_observation import inspect_api
from scripts.m3_funding_continuity import private_directory, source_anchor
from scripts.serve_m3_application import observe as observe_infrastructure


@contextmanager
def process_lock(pack: CalibrationPackage) -> Iterator[None]:
    private_directory(pack.directory)
    descriptor = os.open(
        pack.directory / "process.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise CalibrationPackageStopped("private_calibration_process_lock_required")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CalibrationPackageStopped("calibration_process_already_active") from None
        yield
    finally:
        os.close(descriptor)


async def prerequisites(
    pack: CalibrationPackage, *, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    app = pack.funding.intent.application
    snapshot = await funding_database.observe(app)
    api = await inspect_api(pack.funding.intent, transport=transport)
    funding = api["funding"]
    state = funding_database.inspect(
        snapshot,
        pack.plan["tenant_id"],
        funding["http_status"],
        funding.get("original_receipt"),
    )
    anchor = source_anchor(pack.funding, snapshot, create=False)
    missing: list[str] = []
    if state != "original_enrollment_verified":
        missing.append("original_funding_enrollment")
    if not anchor:
        missing.append("canonical_original_funding_source")
    try:
        reference = executor_reference(pack)
    except FileNotFoundError:
        reference = None
        missing.append("actual_independent_executor_reference")
    scope = (
        await bindings.inspect_executor(pack, reference, transport=transport) if reference else None
    )
    _, bucket = await bindings.private_store(pack, transport=transport)
    after = await funding_database.observe(app)
    funding_database.require_preserved(snapshot, after)
    funding_database.inspect(
        after,
        pack.funding.plan["tenant_id"],
        funding["http_status"],
        funding.get("original_receipt"),
    )
    load(pack.directory / "plan.json")
    return {
        "status": "observed_prerequisites_incomplete"
        if missing
        else "observed_prerequisites_runtime_still_closed",
        "missing": missing,
        "funding": funding_database.summary(after),
        "canonical_source_bound": anchor,
        "api_and_original_assets": api,
        "executor_scope": scope,
        "private_store": bucket,
        "provider_credentials_read": False,
        "models_enabled": False,
        "workers_started": False,
        "model_run_ready": False,
    }


def persist_materialization(pack: CalibrationPackage, value: MaterializedCalibration) -> None:
    if (pack.directory / "run-plan.json").exists() or (
        pack.directory / "run-plan.json"
    ).is_symlink():
        raise CalibrationPackageStopped("original_calibration_materialization_already_exists")
    write_private(pack.directory / "run-plan.json", value.plan.model_dump_json(indent=2) + "\n")
    write_private(
        pack.directory / "materialization.json",
        json.dumps(
            {
                "package_checksum": pack.checksum,
                "run_id": str(value.plan.run_id),
                "plan_checksum": value.plan.checksum,
                "inventory_binding_id": str(value.inventory.binding_id),
                "runtime_source_sha256": pack.plan["source_sha256"],
                "executor_reference_sha256": checksum(Path(pack.plan["executor_reference"])),
                "state": "materialized_not_registered",
                "credential_values_archived": False,
                "credential_hashes_archived": False,
            },
            indent=2,
        )
        + "\n",
    )


async def drive(
    pack: CalibrationPackage,
    value: MaterializedCalibration,
    runtime: CalibrationRuntime,
    client: Client,
) -> dict[str, Any]:
    plan = value.plan
    expected = calibration_workflow_id(plan.tenant_id, plan.run_id)
    async with asyncio.timeout(680), runtime.worker(client):
        ready = False
        for _ in range(10):
            if await probe_owned_pollers(
                client,
                (
                    (CALIBRATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                    (CALIBRATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                ),
            ):
                ready = True
                break
            await asyncio.sleep(0.2)
        if not ready:
            raise CalibrationPackageStopped("owned_calibration_poller_not_ready")
        write_private(
            pack.directory / "start-attempt.json",
            json.dumps(
                {
                    "run_id": str(plan.run_id),
                    "plan_checksum": plan.checksum,
                    "workflow_id": expected,
                    "task_ids": [str(t.task_id) for t in plan.tasks],
                    "automatic_retry": False,
                },
                indent=2,
            )
            + "\n",
        )
        handle = None
        try:
            if await runtime.launch(client) != expected:
                raise CalibrationPackageStopped("original_calibration_workflow_identity_changed")
            current = client.get_workflow_handle(expected, result_type=CalibrationRunResult)
            described = await current.describe(rpc_timeout=timedelta(seconds=5))
            if (
                described.id != expected
                or described.namespace != client.namespace
                or described.workflow_type != CALIBRATION_WORKFLOW
                or described.task_queue != CALIBRATION_QUEUE
                or not described.run_id
            ):
                raise CalibrationPackageStopped("actual_calibration_native_execution_changed")
            handle = client.get_workflow_handle(
                expected, run_id=described.run_id, result_type=CalibrationRunResult
            )
            async with asyncio.timeout(670):
                result = await handle.result()
            if result.run_id != plan.run_id or [r.task_id for r in result.results] != [
                t.task_id for t in plan.tasks
            ]:
                raise CalibrationPackageStopped(
                    "actual_calibration_result_differs_from_original_plan"
                )
        except BaseException:
            # Do not reconstruct inventory or retry launch after an unknown SQL/native result.
            if handle is not None:
                try:
                    await asyncio.shield(handle.cancel(rpc_timeout=timedelta(seconds=3)))
                except Exception as cancellation_error:
                    write_private(
                        pack.directory / ("cancellation-unknown-" + uuid4().hex + ".json"),
                        json.dumps(
                            {
                                "workflow_id": expected,
                                "rpc_outcome": "unknown",
                                "terminal_state_confirmed": False,
                                "error_type": type(cancellation_error).__name__,
                            },
                            indent=2,
                        )
                        + "\n",
                    )
            raise
        history = await handle.fetch_history(rpc_timeout=timedelta(seconds=5))
        raw = history.to_json()
        if len(raw.encode()) > 8 * 1024 * 1024:
            raise CalibrationPackageStopped("bounded_calibration_history_required")
        write_private(pack.directory / "parent-history.json", raw + "\n")
        write_private(
            pack.directory / "native-result.json", result.model_dump_json(indent=2) + "\n"
        )
        return {
            "status": "calibration_observed_unverified",
            "workflow_id": expected,
            "native_run_id": described.run_id,
            "parent_history_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "task_ids": [str(t.task_id) for t in plan.tasks],
            "observations": sum(len(r.observations) for r in result.results),
            "stop_reasons": [r.stop_reason for r in result.results],
            "actual_cost_status": "unknown",
            "metering_status": "unverified",
            "holds_released": False,
            "normal_calls_enabled": False,
            "m3_qualification_issued": False,
        }


async def run_package(pack: CalibrationPackage) -> dict[str, Any]:
    if (
        (pack.directory / "run-plan.json").exists()
        or (pack.directory / "run-plan.json").is_symlink()
        or (pack.directory / "start-attempt.json").exists()
    ):
        raise CalibrationPackageStopped("read_original_run_only_no_credential_reload_or_resend")
    observed = await prerequisites(pack)
    if observed["missing"]:
        raise CalibrationPackageStopped("actual_calibration_prerequisites_incomplete")
    reference = executor_reference(pack)
    settings = service_settings(pack)
    engine = create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)
    try:
        executor, collector = await bindings.bind_services(pack, reference, engine)
        client = await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            runtime=safe_temporal_runtime(),
            identity="gridcrew-m3-calibration:" + UUID(pack.plan["run_request_id"]).hex,
            data_converter=DATA_CONVERTER,
        )
        configured = model_settings(Path(pack.plan["model_environment_reference"]))
        value = materialize(pack, reference, configured)
        switch = CalibrationSwitch(
            enabled=True,
            authorized_run_id=value.plan.run_id,
            authorized_plan_checksum=value.plan.checksum,
        )
        authorization = bindings.authorization(engine)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        authority = CalibrationAuthority(
            authorization, switch, executor, collector, environment="development"
        )
        async with sessions() as session:
            await authority.require(session, value.plan)
        store, _ = await bindings.private_store(pack)
        load(pack.directory / "plan.json")
        write_private(pack.directory / "preflight.json", json.dumps(observed, indent=2) + "\n")
        persist_materialization(pack, value)
        runtime = calibration_runtime(
            client=client,
            plan=value.plan,
            inventory=value.inventory,
            authorization=authorization,
            executor=executor,
            collector=collector,
            sessions=sessions,
            blobs=store,
            reference_path=reference_selection(pack.plan["target_keys"][0])[0],
            environment="development",
            switch=switch,
        )
        result = await drive(pack, value, runtime, client)
        after = await funding_database.observe(pack.funding.intent.application)
        result["funding_after"] = funding_database.summary(after)
        if not source_anchor(pack.funding, after, create=False):
            raise CalibrationPackageStopped("original_funding_source_anchor_missing_after_run")
        return result
    finally:
        await engine.dispose()


async def inspect_original(pack: CalibrationPackage) -> dict[str, Any] | None:
    path = pack.directory / "run-plan.json"
    if not path.exists() and not path.is_symlink():
        return None
    plan = CalibrationPlan.model_validate(private_json(path))
    original = private_json(pack.directory / "materialization.json")
    if (
        str(plan.run_id) != pack.plan["run_request_id"]
        or original["package_checksum"] != pack.checksum
        or original["plan_checksum"] != plan.checksum
    ):
        raise CalibrationPackageStopped("original_materialized_plan_changed")
    settings = service_settings(pack)
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            row = await session.get(ModelCalibrationRun, (plan.tenant_id, plan.run_id))
            if row is not None and (
                row.checksum != plan.checksum
                or canonical(row.document) != canonical(plan.model_dump(mode="json"))
            ):
                raise CalibrationPackageStopped("original_registered_calibration_plan_changed")
            sends = (
                await session.scalars(
                    select(ModelCalibrationSend.call_id).where(
                        ModelCalibrationSend.tenant_id == plan.tenant_id,
                        ModelCalibrationSend.run_id == plan.run_id,
                    )
                )
            ).all()
        return {
            "run_id": str(plan.run_id),
            "plan_checksum": plan.checksum,
            "registered_in_original_database": row is not None,
            "native_execution_state": "not_observed_by_this_read",
            "persisted_send_count": len(sends),
            "provider_credentials_read": False,
            "runtime_restarted": False,
            "unknown_sends_retried": False,
            "model_run_ready": False,
        }
    finally:
        await engine.dispose()


def execute(pack: CalibrationPackage, *, mode: str) -> dict[str, Any]:
    output = pack.directory / ("execution-" + uuid4().hex + ".json")
    result: dict[str, Any] = {
        "status": "failed",
        "mode": mode,
        "package_checksum": pack.checksum,
        "started_at": datetime.now(UTC).isoformat(),
        "funding_enrolled_by_runner": False,
        "frontend_started": False,
    }
    try:
        observe_infrastructure(pack.funding.intent.application)
        load(pack.directory / "plan.json")
        if mode == "inspect":
            result["prerequisites"] = asyncio.run(prerequisites(pack))
            result["original_run"] = asyncio.run(inspect_original(pack))
            result["status"] = result["prerequisites"]["status"]
        elif mode == "run":
            with process_lock(pack):
                result["observation"] = asyncio.run(run_package(pack))
            result["status"] = result["observation"]["status"]
        else:
            raise CalibrationPackageStopped("explicit_calibration_mode_required")
    except BaseException as error:
        result["error_type"] = type(error).__name__
        if isinstance(error, CalibrationPackageStopped):
            result["stop_code"] = error.code
        raise
    finally:
        result["finished_at"] = datetime.now(UTC).isoformat()
        write_private(output, json.dumps(result, indent=2) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--funding-plan", type=Path)
    parser.add_argument("--executor-plan", type=Path)
    parser.add_argument("--model-env-file", type=Path)
    parser.add_argument("--output", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inspect", action="store_true")
    modes.add_argument("--run", action="store_true")
    args = parser.parse_args()
    try:
        inputs = (args.funding_plan, args.executor_plan, args.model_env_file, args.output)
        if all(inputs) and not args.plan and not args.inspect and not args.run:
            prepare(*inputs)
            print("Calibration scope prepared offline; no credentials read or runtime started.")
            return
        if not args.plan or any(inputs):
            parser.error(
                "prepare with four explicit references/output, or use --plan to review/inspect/run"
            )
        pack = load(args.plan)
        if args.inspect or args.run:
            result = execute(pack, mode="run" if args.run else "inspect")
            print(
                "Calibration status: "
                + str(result["status"])
                + "; originals retained, no qualification issued."
            )
        else:
            print(
                "Calibration scope reviewed offline; keys, models and worker runtime remain closed."
            )
    except (Exception, KeyboardInterrupt) as error:
        code = error.code if isinstance(error, CalibrationPackageStopped) else type(error).__name__
        print("Calibration package stopped (" + code + "); no automatic restart or resend.")
        raise SystemExit(130 if isinstance(error, KeyboardInterrupt) else 1) from None


if __name__ == "__main__":
    main()
