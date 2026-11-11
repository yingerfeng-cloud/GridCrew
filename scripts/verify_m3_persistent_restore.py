"""Restore actual M3 registry/evaluation/call/object media to one new empty target.

Run only with all original application actors stopped and native Tasks closed.
The target starts only PostgreSQL, S3 and (after import) Temporal. It never
starts an API, identity server, Worker, model, tool or Schedule. Original source
containers/volumes are preserved; only the exact newly minted target is cleaned.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts import m2_backup_restore as shared  # noqa: E402
from scripts.m2_verification_restore import owned_cleanup, write_private_json  # noqa: E402
from scripts.m2_verification_runner import docker_resource_inventory  # noqa: E402
from scripts.m3_backup_scope import OriginalM3BackupGuard, require_m3_cut  # noqa: E402
from scripts.m3_database_support import controlled_environment  # noqa: E402
from scripts.verify_m2_persistence_restore import compose, values, write_environment  # noqa: E402

ACTOR_PORTS = (36556, 39101, 39102, 39103, 39104, 39105, 39106, 39107)


def require_no_actors() -> None:
    for port in ACTOR_PORTS:
        with socket.socket() as connection:
            connection.settimeout(0.25)
            if connection.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError("Original M3 application actor is still listening")


def environment(
    project: str,
    host: dict[str, str],
    private: dict[str, str],
    namespace: str,
    *,
    postgres_port: int | str,
) -> shared.Environment:
    pg = str(postgres_port)
    if not pg.isdecimal() or not 1024 <= int(pg) <= 65535:
        raise RuntimeError("Explicit original/target loopback PostgreSQL port required")
    passwords = {
        "gridcrew": "GRIDCREW_MIGRATION_POSTGRES_PASSWORD",
        "keycloak": "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD",
        "temporal": "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
        "temporal_visibility": "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
    }
    admin_password = quote(private["GRIDCREW_POSTGRES_ADMIN_PASSWORD"], safe="")
    return shared.Environment(
        project=project,
        databases={
            name: f"postgresql://{shared.DATABASE_ROLES[name]}:"
            f"{quote(private[key], safe='')}@127.0.0.1:{pg}/{name}"
            for name, key in passwords.items()
        },
        admin_url=f"postgresql://postgres:{admin_password}@127.0.0.1:{pg}/postgres",
        endpoint=host["GRIDCREW_S3_ENDPOINT"],
        access_key=private["GRIDCREW_S3_ACCESS_KEY"],
        secret_key=private["GRIDCREW_S3_SECRET_KEY"],
        bucket=host["GRIDCREW_S3_BUCKET"],
        namespace=namespace,
    )


def resource_equivalence(
    before: dict[str, Any], after: dict[str, Any], guard: OriginalM3BackupGuard
) -> None:
    expected = copy.deepcopy(before)
    actual = copy.deepcopy(after)
    restarted = {guard.resources["containers"][name]["id"] for name in ("keycloak", "temporal")}
    if set(expected) != {"containers", "networks", "volumes"} or set(actual) != set(expected):
        raise RuntimeError("Complete resource inventories are required")
    for identity in restarted:
        if identity not in expected["containers"] or identity not in actual["containers"]:
            raise RuntimeError("Original restored container disappeared")
        # Only the two explicitly stopped/restarted owned containers may have a new start time.
        expected["containers"][identity].pop("started")
        actual["containers"][identity].pop("started")
    for value in (expected, actual):
        network = value["networks"].get(guard.resources["network_id"])
        if network is None:
            raise RuntimeError("Original dedicated network disappeared")
        for identity in restarted:
            endpoint = network["containers"].get(identity)
            if endpoint is None:
                raise RuntimeError("Original restored endpoint disappeared")
            endpoint.pop("EndpointID", None)
    if expected != actual:
        raise RuntimeError("Preexisting/default bridge or other resource changed")


async def require_native_idle(address: str, namespace: str) -> None:
    client = await Client.connect(address, namespace=namespace)
    async for _ in client.list_workflows(query='ExecutionStatus = "Running"', page_size=1):
        raise RuntimeError("Original native Task is still running")
    async for _ in await client.list_schedules(page_size=1):
        raise RuntimeError("Original native Schedule must not be present")


async def verify_target_histories(
    address: str, manifest: dict[str, Any], output: Path
) -> dict[str, Any]:
    client = await Client.connect(address, namespace=manifest["native"]["namespace"])
    namespace = await client.workflow_service.describe_namespace(
        DescribeNamespaceRequest(namespace=manifest["native"]["namespace"])
    )
    if namespace.namespace_info.id != manifest["native"]["namespace_id"]:
        raise RuntimeError("Restored namespace identity differs")
    rows = []
    for old in manifest["native"]["runs"]:
        handle = client.get_workflow_handle(old["workflow_id"], run_id=old["run_id"])
        description = await handle.describe()
        history = await handle.fetch_history()
        digest = hashlib.sha256(history.to_json().encode()).hexdigest()
        if (
            description.status is None
            or description.status.name != old["status"]
            or digest != old["history_sha256"]
        ):
            raise RuntimeError("Original restored native History or close differs")
        rows.append({"workflow_id": old["workflow_id"], "run_id": old["run_id"], "sha256": digest})
    async for _ in client.list_workflows(query='ExecutionStatus = "Running"', page_size=1):
        raise RuntimeError("Isolated restore unexpectedly resumed a Workflow")
    result = {"all_original_native_histories_match": True, "checked": len(rows), "histories": rows}
    write_private_json(output, result)
    return result


def restore_original_services(guard: OriginalM3BackupGuard) -> None:
    for name in ("temporal", "keycloak"):
        current = guard.original_inventory()
        if not current[name]["state"]["Running"]:
            shared._docker(["start", guard.resources["containers"][name]["id"]])
    deadline = time.monotonic() + 180
    while True:
        current = guard.original_inventory()
        if all(
            current[name]["state"]["Health"]["Status"] == "healthy"
            for name in ("temporal", "keycloak")
        ):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Original services did not return healthy")
        time.sleep(1)


def run(guard: OriginalM3BackupGuard, output: Path) -> dict[str, Any]:
    if output.exists() or output.is_symlink():
        raise RuntimeError("M3 restore output must be new")
    require_no_actors()
    pack = guard.pack
    asyncio.run(require_native_idle(pack.host["GRIDCREW_TEMPORAL_ADDRESS"], pack.plan["namespace"]))
    original = guard.original_inventory()
    if any(
        not original[name]["state"]["Running"]
        or original[name]["state"]["Health"]["Status"] != "healthy"
        for name in ("postgres", "seaweedfs", "keycloak", "temporal")
    ):
        raise RuntimeError("Original persistent services must begin healthy")
    before = docker_resource_inventory()
    output.mkdir(mode=0o700)
    write_private_json(output / "resources-before.json", before)
    project = "gridcrew-m2-s6-dr-m3-" + uuid4().hex[:12] + "-restore"
    target_config = values(project)
    target_config["GRIDCREW_TEMPORAL_NAMESPACE"] = pack.plan["namespace"]
    target_config["GRIDCREW_M3_CALLS_ENABLED"] = "false"
    target_config["GRIDCREW_M3_PAID_CALLS_AUTHORIZED"] = "false"
    target_config["GRIDCREW_M3_EGRESS_MODE"] = "deny"
    target_file = output / "target.env"
    write_environment(target_file, target_config)
    source = environment(
        pack.plan["project"],
        pack.host,
        pack.private,
        pack.plan["namespace"],
        postgres_port=pack.plan["ports"]["postgres"],
    )
    target = environment(
        project,
        {
            **target_config,
            "GRIDCREW_S3_ENDPOINT": "http://127.0.0.1:" + target_config["GRIDCREW_S3_PORT"],
        },
        target_config,
        pack.plan["namespace"],
        postgres_port=target_config["GRIDCREW_POSTGRES_PORT"],
    )
    target_attempted = False
    stop_intended = False
    cleanup_complete = False
    result: dict[str, Any] = {"status": "failed", "whole_M3_acceptance": False}
    try:
        target_attempted = True
        compose(target_file, target_config, "up", "-d", "--wait", "postgres", "seaweedfs")
        compose(target_file, target_config, "create", "temporal", "keycloak")
        require_no_actors()
        asyncio.run(
            require_native_idle(pack.host["GRIDCREW_TEMPORAL_ADDRESS"], pack.plan["namespace"])
        )
        guard.original_inventory()
        write_private_json(
            output / "source-stop-intent.json",
            {
                "keycloak_id": original["keycloak"]["id"],
                "temporal_id": original["temporal"]["id"],
                "models_or_Workers": False,
            },
        )
        stop_intended = True
        shared._docker(["stop", "--time", "60", original["keycloak"]["id"]])
        manifest = asyncio.run(
            shared.create_backup(
                output=output / "backup",
                source=source,
                stop_owned_temporal=True,
                guard=guard,
                native_run_limit=4096,
            )
        )
        require_m3_cut(manifest)
        restored = asyncio.run(
            shared.restore_backup(
                backup=output / "backup",
                source=source,
                target=target,
                confirmation=shared.CONFIRMATION,
                receipt=output / "restore-receipt.json",
                guard=guard,
            )
        )
        compose(target_file, target_config, "up", "-d", "--no-deps", "--wait", "temporal")
        histories = asyncio.run(
            verify_target_histories(
                "127.0.0.1:" + target_config["GRIDCREW_M2_DR_TEMPORAL_PORT"],
                manifest,
                output / "native-restored-histories.json",
            )
        )
        result.update(
            status="actual_M3_persistent_media_and_native_restore_verified",
            backup_id=manifest["backup_id"],
            target_project=project,
            four_database_content_and_ACLs=restored[
                "four_database_content_and_acl_hashes_verified"
            ],
            original_object_bytes=restored["object_hashes_verified"],
            original_histories_checked=histories["checked"],
            target_models_tools_API_Workers=0,
            Task_resumption_not_attempted=True,
        )
    except BaseException as error:
        result["error_type"] = type(error).__name__
        raise
    finally:
        cleanup_errors = []
        if target_attempted:
            try:
                observed = docker_resource_inventory()
                present = any(
                    row.get("project") == project
                    or str(row.get("name", "")).lstrip("/").startswith(project + "-")
                    for group in observed.values()
                    for row in group.values()
                )
                if present:
                    owned_cleanup(target_file)
                cleanup_complete = True
            except Exception as error:
                cleanup_errors.append({"stage": "new_target_cleanup", "type": type(error).__name__})
        original_restored = False
        if stop_intended:
            try:
                restore_original_services(guard)
                original_restored = True
            except Exception as error:
                cleanup_errors.append(
                    {"stage": "original_services_restore", "type": type(error).__name__}
                )
        resources_preserved = False
        try:
            after = docker_resource_inventory()
            write_private_json(output / "resources-after.json", after)
            resource_equivalence(before, after, guard)
            resources_preserved = True
        except Exception as error:
            cleanup_errors.append(
                {"stage": "global_resource_comparison", "type": type(error).__name__}
            )
        result.update(
            exact_new_target_cleaned=cleanup_complete,
            original_resources_preserved=resources_preserved,
            original_services_restored=original_restored,
            cleanup_errors=cleanup_errors,
        )
        if cleanup_errors:
            result["status"] = "failed_cleanup_or_resource_restoration"
        write_private_json(output / "result.json", result)
        if cleanup_errors:
            raise RuntimeError("M3 restore cleanup/resource errors retained in private result")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-root", type=Path, required=True)
    parser.add_argument("--infrastructure-plan", type=Path, required=True)
    parser.add_argument("--original-resources", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    safe = controlled_environment(os.environ)
    os.environ.clear()
    os.environ.update(safe)
    guard = OriginalM3BackupGuard.from_references(
        args.infrastructure_plan, args.original_resources, root=args.original_root
    )
    output = args.output.absolute()
    if not output.is_relative_to(args.original_root / ".tools") or not output.name.startswith(
        "m3-s6-persistent-"
    ):
        parser.error("restore output must be a new dedicated M3 private directory")
    if args.execute:
        print(json.dumps(run(guard, output)), flush=True)
    else:
        print("M3 restore references reviewed offline; no services or credentials sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
