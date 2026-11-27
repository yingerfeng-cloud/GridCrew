"""Restore actual M3 registry/evaluation/call/object media to one new empty target.

Creating a new cut requires all original application actors stopped and Tasks closed.
An existing pinned cut can be verified on a new target while the original stays online.
The target starts only PostgreSQL, S3 and (after import) Temporal. It never
starts an API, identity server, Worker, model, tool or Schedule. Original source
containers/volumes are preserved; only the exact newly minted target is cleaned.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import ipaddress
import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from temporalio.client import Client

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts import m2_backup_restore as shared  # noqa: E402
from scripts.m2_verification_restore import owned_cleanup, write_private_json  # noqa: E402
from scripts.m2_verification_runner import docker_resource_inventory  # noqa: E402
from scripts.m3_backup_scope import (  # noqa: E402
    OriginalM3BackupGuard,
    require_m3_cut,
    require_source_score_rows,
    restored_evaluation_files,
    reviewed_probe_namespaces,
)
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
    if set(expected) != {"containers", "networks", "volumes"} or set(actual) != set(expected):
        raise RuntimeError("Complete resource inventories are required")
    for name in ("keycloak", "temporal"):
        identity = guard.resources["containers"][name]["id"]
        if identity not in expected["containers"] or identity not in actual["containers"]:
            raise RuntimeError("Original restored container disappeared")
        if expected["containers"][identity]["started"] == actual["containers"][identity]["started"]:
            continue
        expected["containers"][identity].pop("started")
        actual["containers"][identity].pop("started")
        endpoints = []
        for value in (expected, actual):
            network = value["networks"].get(guard.resources["network_id"])
            if network is None:
                raise RuntimeError("Original dedicated network disappeared")
            endpoint = network["containers"].get(identity)
            if endpoint is None:
                raise RuntimeError("Original restored endpoint disappeared")
            endpoints.append(endpoint)
        old, new = endpoints
        service = guard.pack.compose["services"][name]
        if old["EndpointID"] != new["EndpointID"]:
            old.pop("EndpointID")
            new.pop("EndpointID")
            # Docker assigns a new MAC when it reattaches a dynamic endpoint.
            if isinstance(service["networks"], list) and not service.get("mac_address"):
                old.pop("MacAddress", None)
                new.pop("MacAddress", None)
    if expected != actual:
        raise RuntimeError("Preexisting/default bridge or other resource changed")


async def require_native_idle(address: str, namespace: str) -> None:
    client = await Client.connect(address, namespace=namespace)
    async for _ in client.list_workflows(query='ExecutionStatus = "Running"', page_size=1):
        raise RuntimeError("Original native Task is still running")
    async for _ in await client.list_schedules(page_size=1):
        raise RuntimeError("Original native Schedule must not be present")


def history_content_sha256(data: str | bytes) -> str:
    # Protobuf map keys can be emitted in different orders by two SDK processes.
    canonical = json.dumps(json.loads(data), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def verify_target_histories(
    address: str, manifest: dict[str, Any], backup: Path, output: Path
) -> dict[str, Any]:
    client = await Client.connect(address, namespace=manifest["native"]["namespace"])
    ids = await shared.verify_namespace_scope(client, manifest["native"].get("reviewed_namespaces"))
    if ids[client.namespace] != manifest["native"]["namespace_id"]:
        raise RuntimeError("Restored namespace identity differs")
    rows = []
    for old in manifest["native"]["runs"]:
        handle = client.get_workflow_handle(old["workflow_id"], run_id=old["run_id"])
        description = await handle.describe()
        history = await handle.fetch_history()
        original = shared._archive(backup, old).read_bytes()
        restored = history.to_json().encode()
        digest = history_content_sha256(original)
        if (
            description.status is None
            or description.status.name != old["status"]
            or history_content_sha256(restored) != digest
        ):
            raise RuntimeError(f"Restored native History or close differs for Run {old['run_id']}")
        rows.append(
            {
                "workflow_id": old["workflow_id"],
                "run_id": old["run_id"],
                "sha256": old["history_sha256"],
                "restored_raw_sha256": hashlib.sha256(restored).hexdigest(),
                "content_sha256": digest,
            }
        )
    executions = {(item.id, item.run_id) async for item in client.list_workflows()}
    if executions != {(row["workflow_id"], row["run_id"]) for row in rows}:
        raise RuntimeError("Restored native execution inventory differs from the cut")
    async for _ in client.list_workflows(query='ExecutionStatus = "Running"', page_size=1):
        raise RuntimeError("Isolated restore unexpectedly resumed a Workflow")
    result = {"all_original_native_histories_match": True, "checked": len(rows), "histories": rows}
    write_private_json(output, result)
    return result


def restore_original_services(
    guard: OriginalM3BackupGuard, original_inventory: dict[str, Any] | None = None
) -> None:
    services = ["temporal", "keycloak"]
    if original_inventory is not None:
        endpoints = original_inventory["networks"][guard.resources["network_id"]]["containers"]
        # Docker allocates the first free IPv4 address on this dedicated network.
        services.sort(
            key=lambda name: int(
                ipaddress.IPv4Interface(
                    endpoints[guard.resources["containers"][name]["id"]]["IPv4Address"]
                ).ip
            )
        )
    for name in services:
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


def run(
    guard: OriginalM3BackupGuard,
    output: Path,
    *,
    before_first_score: bool = False,
    reviewed_namespaces: dict[str, str] | None = None,
    sealed_backup: tuple[Path, str] | None = None,
) -> dict[str, Any]:
    if output.exists() or output.is_symlink():
        raise RuntimeError("M3 restore output must be new")
    if sealed_backup is None:
        require_no_actors()
    pack = guard.pack
    if sealed_backup is None:
        asyncio.run(
            require_native_idle(pack.host["GRIDCREW_TEMPORAL_ADDRESS"], pack.plan["namespace"])
        )
    source = environment(
        pack.plan["project"],
        pack.host,
        pack.private,
        pack.plan["namespace"],
        postgres_port=pack.plan["ports"]["postgres"],
    )
    backup = output / "backup" if sealed_backup is None else sealed_backup[0]
    if sealed_backup is not None:
        manifest = shared.load_manifest(backup, expected_sha256=sealed_backup[1])
        shared.require_manifest_source(manifest, source)
        if manifest["native"].get("reviewed_namespaces") != reviewed_namespaces:
            raise shared.BackupError(
                "retained namespace directory differs from the reviewed original"
            )
        require_m3_cut(manifest, before_first_score=before_first_score)
    original = guard.original_inventory()
    if any(
        not original[name]["state"]["Running"]
        or original[name]["state"]["Health"]["Status"] != "healthy"
        for name in ("postgres", "seaweedfs", "keycloak", "temporal")
    ):
        raise RuntimeError("Original persistent services must begin healthy")
    if sealed_backup is None:
        asyncio.run(
            require_source_score_rows(
                source.databases["gridcrew"], before_first_score=before_first_score
            )
        )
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
        if sealed_backup is None:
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
                    output=backup,
                    source=source,
                    stop_owned_temporal=True,
                    guard=guard,
                    native_run_limit=4096,
                    reviewed_namespaces=reviewed_namespaces,
                )
            )
            require_m3_cut(manifest, before_first_score=before_first_score)
            restored = asyncio.run(
                shared.restore_backup(
                    backup=backup,
                    source=source,
                    target=target,
                    confirmation=shared.CONFIRMATION,
                    receipt=output / "restore-receipt.json",
                    guard=guard,
                )
            )
        else:
            restored = asyncio.run(
                shared.restore_isolated_target(
                    backup=backup,
                    manifest=manifest,
                    target=target,
                    service_guard=shared._guard,
                    source_networks=set(original["postgres"]["networks"]),
                    expected_snapshots={
                        name: manifest["databases"][name]["effective_snapshot"]
                        for name in shared.DATABASE_ROLES
                    },
                )
            )
            restored["retained_manifest_sha256"] = sealed_backup[1]
            write_private_json(output / "restore-receipt.json", restored)
        evaluation_files = asyncio.run(restored_evaluation_files(target.databases["gridcrew"]))
        compose(target_file, target_config, "up", "-d", "--no-deps", "--wait", "temporal")
        histories = asyncio.run(
            verify_target_histories(
                "127.0.0.1:" + target_config["GRIDCREW_M2_DR_TEMPORAL_PORT"],
                manifest,
                backup,
                output / "native-restored-histories.json",
            )
        )
        result.update(
            status="actual_M3_pre_score_persistent_media_and_native_restore_verified"
            if before_first_score
            else "actual_M3_persistent_media_and_native_restore_verified",
            backup_id=manifest["backup_id"],
            target_project=project,
            restored_evaluation_files=evaluation_files,
            formal_score_rows=manifest["databases"]["gridcrew"]["snapshot"]["tables"][
                "evaluation_results"
            ]["rows"],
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
                restore_original_services(guard, before)
                original_restored = True
            except Exception as error:
                cleanup_errors.append(
                    {"stage": "original_services_restore", "type": type(error).__name__}
                )
        resources_preserved = False
        try:
            after = docker_resource_inventory()
            write_private_json(output / "resources-after.json", after)
            if sealed_backup is None:
                resource_equivalence(before, after, guard)
            elif before != after:
                raise RuntimeError("preexisting resources changed during isolated media import")
            resources_preserved = True
        except Exception as error:
            cleanup_errors.append(
                {"stage": "global_resource_comparison", "type": type(error).__name__}
            )
        result.update(
            exact_new_target_cleaned=cleanup_complete,
            original_resources_preserved=resources_preserved,
            original_services_stopped=stop_intended,
            original_services_restored=original_restored if sealed_backup is None else None,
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
    parser.add_argument(
        "--sealed-backup",
        nargs=2,
        metavar=("DIRECTORY", "MANIFEST_SHA256"),
        help="Restore a pinned M3 cut to a new target while the original stays online.",
    )
    parser.add_argument(
        "--empty-probe",
        nargs=2,
        type=Path,
        metavar=("CREATION_RECEIPT", "NAMESPACE_DIRECTORY"),
        help="Verify an archived M3 probe identity and require it empty on source and restore.",
    )
    parser.add_argument(
        "--before-first-score",
        action="store_true",
        help="Verify real evaluation files in a cut with all three formal result tables empty.",
    )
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
    reviewed = (
        reviewed_probe_namespaces(
            args.empty_probe[0], args.empty_probe[1], guard.pack.plan["namespace"]
        )
        if args.empty_probe
        else None
    )
    retained = None
    if args.sealed_backup:
        media = Path(args.sealed_backup[0]).absolute()
        if (
            media.resolve() != media
            or not media.is_relative_to(args.original_root / ".tools")
            or media.name != "backup"
            or not media.parent.name.startswith("m3-s6-persistent-")
        ):
            parser.error("retained backup must be a dedicated original M3 cut")
        retained = (media, args.sealed_backup[1])
    if args.execute:
        print(
            json.dumps(
                run(
                    guard,
                    output,
                    before_first_score=args.before_first_score,
                    reviewed_namespaces=reviewed,
                    sealed_backup=retained,
                )
            ),
            flush=True,
        )
    else:
        print("M3 restore references reviewed offline; no services or credentials sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
