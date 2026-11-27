"""Fail-closed, local Compose M2 persistent-layer backup and empty-target restore.

This tool is deliberately restricted to owned S6/S7 verification projects. It
does not stop arbitrary projects, resume Tasks, enable Schedules, or claim RTO
for business recovery. Dumps and native History are sensitive, private media.
M1 behaviour is unchanged; M2 preserves ACLs rather than regranting access.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import uuid4

from sqlalchemy import inspect, text
from temporalio.api.workflowservice.v1 import ListNamespacesRequest
from temporalio.client import Client

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts import m1_backup_restore as common  # noqa: E402

BackupError = common.BackupError
SCHEMA = "gridcrew-m2-coordinated-backup-v1"
CONFIRMATION = "RESTORE_M2_TO_EMPTY_ISOLATED_TARGET"
PROJECT_PATTERN = re.compile(r"^gridcrew-m2-(?:s6-dr|verify)-[a-z0-9][a-z0-9-]{0,40}$")
DATABASE_ROLES = {
    "gridcrew": "gridcrew_migrator",
    "keycloak": "keycloak",
    "temporal": "temporal",
    "temporal_visibility": "temporal",
}
SUPPORT = {"postgres", "seaweedfs"}
WRITERS = {
    "api",
    "keycloak",
    "keycloak-init",
    "migrate",
    "dispatcher",
    "event-publisher",
    "worker-agent",
    "worker-tool",
    "worker-artifact",
    "temporal",
    "temporal-schema",
    "temporal-namespace",
    "temporal-ui",
    "web",
}
MAX_NATIVE_RUNS = 1000
POSTGRES_CLIENT_IMAGES = {
    common.DEFAULT_POSTGRES_IMAGE,
    common.DEFAULT_POSTGRES_IMAGE.replace(
        "postgres:", "public.ecr.aws/docker/library/postgres:", 1
    ),
}


@dataclass(frozen=True)
class Environment:
    project: str
    databases: dict[str, str]
    admin_url: str
    endpoint: str
    access_key: str
    secret_key: str
    bucket: str
    namespace: str

    @classmethod
    def load(cls, prefix: str) -> Environment:
        def required(suffix: str) -> str:
            return common._required_environment(prefix + suffix)

        return cls(
            project=required("PROJECT"),
            databases={name: required(name.upper() + "_DATABASE_URL") for name in DATABASE_ROLES},
            admin_url=required("ADMIN_DATABASE_URL"),
            endpoint=required("S3_ENDPOINT"),
            access_key=required("S3_ACCESS_KEY"),
            secret_key=required("S3_SECRET_KEY"),
            bucket=required("S3_BUCKET"),
            namespace=required("NAMESPACE"),
        )

    def client(self) -> Any:
        return common._s3_client(self.endpoint, self.access_key, self.secret_key)


def _docker(arguments: list[str]) -> str:
    result = subprocess.run(
        ["docker", *arguments], check=False, capture_output=True, text=True, timeout=90
    )
    if result.returncode:
        raise BackupError("owned Compose inspection/control failed")
    return result.stdout


def _containers(project: str) -> dict[str, dict[str, Any]]:
    if not PROJECT_PATTERN.fullmatch(project):
        raise BackupError("project is outside the owned M2 disaster-recovery scope")
    return containers_for_verified_project(project)


def containers_for_verified_project(project: str) -> dict[str, dict[str, Any]]:
    """Inspect only after the caller has verified its milestone resource proof."""
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,100}", project) is None:
        raise BackupError("exact verified project name is required")
    ids = _docker(["ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"]).split()
    if not ids:
        raise BackupError("owned project has no containers")
    # Never ask Docker to output Config.Env or credentials.
    template = (
        '{"id":{{json .Id}},"image":{{json .Config.Image}},"image_id":{{json .Image}},'
        '"restart_count":{{json .RestartCount}},'
        '"labels":{{json .Config.Labels}},"state":{'
        '"Running":{{json .State.Running}},"Paused":{{json .State.Paused}},'
        '"ExitCode":{{json .State.ExitCode}},"OOMKilled":{{json .State.OOMKilled}},'
        '"StartedAt":{{json .State.StartedAt}},"FinishedAt":{{json .State.FinishedAt}},'
        '"Health":{"Status":{{with index .State "Health"}}{{json .Status}}'
        '{{else}}"none"{{end}}}},'
        '"ports":{{json .NetworkSettings.Ports}},"networks":{{json .NetworkSettings.Networks}}}'
    )
    values = [
        json.loads(line) for line in _docker(["inspect", "--format", template, *ids]).splitlines()
    ]
    result: dict[str, dict[str, Any]] = {}
    for value in values:
        labels = value["labels"]
        service = labels.get("com.docker.compose.service")
        if labels.get("com.docker.compose.project") != project or service in result:
            raise BackupError("project ownership or unique service identity is ambiguous")
        if service not in SUPPORT | WRITERS:
            raise BackupError("owned project has an unrecognised service")
        result[service] = value
    return result


def _port(container: dict[str, Any], port: str) -> int:
    bindings = container["ports"].get(port) or []
    if len(bindings) != 1 or bindings[0].get("HostIp") != "127.0.0.1":
        raise BackupError("persistent-layer endpoint is not exclusively loopback-bound")
    return int(bindings[0]["HostPort"])


def _guard(environment: Environment, *, temporal_running: bool = False) -> dict[str, Any]:
    containers = _containers(environment.project)
    return persistent_service_guard(environment, containers, temporal_running=temporal_running)


def persistent_service_guard(
    environment: Environment,
    containers: dict[str, dict[str, Any]],
    *,
    temporal_running: bool = False,
) -> dict[str, Any]:
    """Unchanged endpoint, stopped-writer, health and isolation rules for a verified inventory."""
    for item in containers.values():
        if set(item["networks"]) != {f"{environment.project}-net"}:
            raise BackupError("service is not confined to its owned isolated network")
    for service in SUPPORT:
        support_item = containers.get(service)
        if (
            not support_item
            or not support_item["state"]["Running"]
            or support_item["state"]["Paused"]
        ):
            raise BackupError("persistent-layer support service is not running")
        if support_item["state"].get("Health", {}).get("Status") != "healthy":
            raise BackupError("persistent-layer support service is not healthy")
    for service, item in containers.items():
        if service not in SUPPORT and item["state"]["Running"]:
            if service != "temporal" or not temporal_running:
                raise BackupError("a persistent-layer writer or ingress is still running")
    native = containers.get("temporal")
    if not native or bool(native["state"]["Running"]) != temporal_running:
        raise BackupError("Temporal must exist in the required stopped/running state")
    if native["state"]["OOMKilled"] or native["state"]["ExitCode"]:
        raise BackupError("Temporal did not stop cleanly or has a previous process failure")
    pg_port = _port(containers["postgres"], "5432/tcp")
    for name, value in environment.databases.items():
        parsed = common._postgres_connection(value)
        if (
            parsed.host != "127.0.0.1"
            or parsed.port != pg_port
            or parsed.database != name
            or parsed.username != DATABASE_ROLES[name]
        ):
            raise BackupError("database endpoint/role differs from the owned project")
    admin = common._postgres_connection(environment.admin_url)
    if (
        admin.host != "127.0.0.1"
        or admin.port != pg_port
        or admin.database != "postgres"
        or admin.username != "postgres"
    ):
        raise BackupError("inspection administrator differs from the owned PostgreSQL")
    endpoint = urlparse(environment.endpoint)
    if (
        endpoint.scheme != "http"
        or endpoint.hostname != "127.0.0.1"
        or endpoint.port != _port(containers["seaweedfs"], "8333/tcp")
        or endpoint.username
        or endpoint.password
        or endpoint.query
        or endpoint.fragment
        or endpoint.path not in {"", "/"}
    ):
        raise BackupError("object endpoint differs from the owned project")
    return containers


async def _no_clients(environment: Environment) -> None:
    engine = common._database_engine(environment.admin_url)
    try:
        async with engine.connect() as connection:
            count = await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname IN ('gridcrew','keycloak','temporal','temporal_visibility') "
                    "AND backend_type = 'client backend'"
                )
            )
            prepared = await connection.scalar(text("SELECT count(*) FROM pg_prepared_xacts"))
            if count or prepared:
                raise BackupError("cut contains an active database client or prepared transaction")
    finally:
        await engine.dispose()


def _digest_rows(rows: list[tuple[Any, ...]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


async def database_snapshot(value: str, *, effective_acl: bool = False) -> dict[str, Any]:
    """Hash exact public data plus ownership/ACLs without exposing row contents."""
    engine = common._database_engine(value)
    try:
        async with engine.connect() as connection:
            unsupported = await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_namespace WHERE nspname NOT IN "
                    "('public','information_schema') AND nspname NOT LIKE 'pg_%'"
                )
            )
            if unsupported:
                raise BackupError("database contains an unsupported application schema")
            names = await connection.run_sync(
                lambda sync: inspect(sync).get_table_names(schema="public")
            )
            tables: dict[str, Any] = {}
            for name in sorted(names):
                quoted = name.replace('"', '""')
                # Quoted catalog identifiers; values are never interpolated.
                rows = await connection.stream(
                    text(
                        f'SELECT row_to_json(t)::text FROM public."{quoted}" t ORDER BY 1'  # noqa: S608
                    )
                )
                digest = hashlib.sha256()
                count = 0
                async for row in rows:
                    data = str(row[0]).encode()
                    digest.update(len(data).to_bytes(8, "big"))
                    digest.update(data)
                    count += 1
                tables[name] = {"rows": count, "sha256": digest.hexdigest()}
            catalogue: dict[str, str] = {}
            queries = {
                "database_acl": "SELECT datname,pg_get_userbyid(datdba),datacl::text "
                "FROM pg_database WHERE datname=current_database()",
                "relations": "SELECT c.relname,c.relkind,r.rolname,c.relacl::text "
                "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "JOIN pg_roles r ON r.oid=c.relowner WHERE n.nspname='public' ORDER BY 1,2",
                "functions": "SELECT p.proname,pg_get_function_identity_arguments(p.oid),"
                "r.rolname,p.proacl::text,p.prosecdef,p.proconfig::text,"
                "pg_get_functiondef(p.oid) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_roles r ON r.oid=p.proowner "
                "WHERE n.nspname='public' ORDER BY 1,2",
                "schema_acl": "SELECT nspname,pg_get_userbyid(nspowner),nspacl::text "
                "FROM pg_namespace WHERE nspname='public'",
                "defaults": "SELECT r.rolname,n.nspname,d.defaclobjtype,d.defaclacl::text "
                "FROM pg_default_acl d JOIN pg_roles r ON r.oid=d.defaclrole "
                "LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace ORDER BY 1,2,3",
                "sequences": "SELECT schemaname,sequencename,sequenceowner,data_type::text,"
                "start_value,min_value,max_value,increment_by,cycle,cache_size,last_value "
                "FROM pg_sequences WHERE schemaname='public' ORDER BY 1,2",
            }
            if effective_acl:
                # ACL array order and NULL vs implicit owner ACL are representation,
                # not privilege differences. Still include every grantee/grantor,
                # privilege and grant option, owners and full function definitions.
                expressions = {
                    "database_acl": ("datacl::text", "datacl", "'d'", "datdba"),
                    "relations": (
                        "c.relacl::text",
                        "c.relacl",
                        "(CASE WHEN c.relkind='S' THEN 's' ELSE 'r' END)::\"char\"",
                        "c.relowner",
                    ),
                    "functions": ("p.proacl::text", "p.proacl", "'f'", "p.proowner"),
                    "schema_acl": ("nspacl::text", "nspacl", "'n'", "nspowner"),
                    "defaults": (
                        "d.defaclacl::text",
                        "d.defaclacl",
                        "d.defaclobjtype",
                        "d.defaclrole",
                    ),
                }
                for name, (raw, acl, kind, owner) in expressions.items():
                    normalized = (
                        "(SELECT array_agg(a::text ORDER BY a::text) FROM "  # noqa: S608 - finite catalogue expressions above
                        f"unnest(COALESCE({acl},acldefault({kind},{owner}))) a)"
                    )
                    queries[name] = queries[name].replace(raw, normalized)
            for name, query in queries.items():
                result = await connection.execute(text(query))
                catalogue[name] = _digest_rows([tuple(row) for row in result])
            return {"tables": tables, "catalogue_sha256": catalogue}
    finally:
        await engine.dispose()


async def _empty_database(value: str) -> bool:
    engine = common._database_engine(value)
    try:
        async with engine.connect() as connection:
            count = await connection.scalar(
                text(
                    "SELECT (SELECT count(*) FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid=c.relnamespace WHERE n.nspname='public') + "
                    "(SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                    "WHERE n.nspname='public') + (SELECT count(*) FROM pg_namespace "
                    "WHERE nspname NOT IN ('public','information_schema') "
                    "AND nspname NOT LIKE 'pg_%')"
                )
            )
            return bool(count == 0)
    finally:
        await engine.dispose()


async def _prepare_empty_gridcrew_acl(value: str, *, expected_defaults: str) -> None:
    """Remove only the approved bootstrap default grant before CREATE TABLE.

    pg_restore ACL replay is additive. Inheriting the bootstrap arw grant during
    table creation would retain UPDATE on immutable facts. The archive itself
    restores the precise per-table ACL and the original default grant afterwards.
    This narrows privileges on an empty, stopped target, never grants privileges.
    """
    if not await _empty_database(value):
        raise BackupError("ACL preparation requires an empty GridCrew target")
    if (await database_snapshot(value))["catalogue_sha256"]["defaults"] != expected_defaults:
        raise BackupError("target default privileges differ from the approved source bootstrap")
    engine = common._database_engine(value)
    try:
        async with engine.begin() as connection:
            unexpected = await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_default_acl d "
                    "JOIN pg_namespace n ON n.oid=d.defaclnamespace "
                    "WHERE n.nspname='public' AND (d.defaclrole <> "
                    "(SELECT oid FROM pg_roles WHERE rolname='gridcrew_migrator') "
                    "OR d.defaclobjtype <> 'r')"
                )
            )
            if unexpected:
                raise BackupError("target has unapproved bootstrap default privileges")
            await connection.execute(
                text(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
                    "REVOKE ALL ON TABLES FROM gridcrew"
                )
            )
    finally:
        await engine.dispose()


async def wait_for_retired_membership(value: str) -> float:
    """Observe v1.31.2's 20-second bootstrap heartbeat filter; never delete rows.

    Complete cluster membership is restored unchanged. Starting a new isolated
    Server while the disconnected source addresses still count as healthy can
    fail bootstrap. Return only when the native filter naturally excludes them.
    Source/target Server must remain stopped throughout this deployment barrier.
    """
    started = asyncio.get_running_loop().time()
    engine = common._database_engine(value)
    try:
        async with asyncio.timeout(45), engine.connect() as connection:
            while True:
                fresh = await connection.scalar(
                    text(
                        "SELECT count(*) FROM cluster_membership WHERE last_heartbeat >= "
                        "(clock_timestamp() AT TIME ZONE 'UTC') - INTERVAL '20 seconds'"
                    )
                )
                if not fresh:
                    return asyncio.get_running_loop().time() - started
                await asyncio.sleep(0.25)
    finally:
        await engine.dispose()


def _postgres(*, value: str, tool: str, directory: Path, name: str) -> None:
    if (
        os.environ.get("GRIDCREW_POSTGRES_CLIENT_IMAGE", common.DEFAULT_POSTGRES_IMAGE)
        not in POSTGRES_CLIENT_IMAGES
    ):
        raise BackupError("M2 recovery requires the locked PostgreSQL client image")
    command, environment = common._postgres_client_command(
        database_url=value,
        tool=tool,
        archive_directory=directory,
        archive_name=f"{name}.dump",
        docker_network=None,
    )
    command.remove("--no-privileges")  # ACLs/default privileges must survive the native archive.
    completed = subprocess.run(
        command, env=environment, capture_output=True, check=False, timeout=300
    )
    if completed.returncode:
        raise BackupError(f"M2 {tool} failed; sensitive diagnostics were not printed")


async def verify_namespace_scope(
    client: Client, reviewed: dict[str, str] | None = None
) -> dict[str, str]:
    listing = await client.workflow_service.list_namespaces(ListNamespacesRequest(page_size=100))
    ids = {item.namespace_info.name: item.namespace_info.id for item in listing.namespaces}
    if (
        listing.next_page_token
        or client.namespace not in ids
        or len(ids) != len(listing.namespaces)
    ):
        raise BackupError("source namespace inventory is incomplete")
    if reviewed is None:
        if ids.keys() - {client.namespace, "temporal-system", "default"}:
            raise BackupError("source contains namespaces outside the isolated recovery scope")
    elif ids != reviewed:
        raise BackupError("native namespace names or IDs differ from the reviewed directory")
    for name in ids.keys() - {client.namespace, "temporal-system"}:
        empty = Client(client.service_client, namespace=name)
        async for _ in empty.list_workflows(page_size=1):
            raise BackupError("secondary namespace contains an out-of-scope execution")
        async for _ in await empty.list_schedules(page_size=1):
            raise BackupError("secondary namespace contains an out-of-scope Schedule")
    return ids


async def _native_cut(
    environment: Environment,
    container: dict[str, Any],
    directory: Path,
    *,
    maximum_runs: int = MAX_NATIVE_RUNS,
    reviewed_namespaces: dict[str, str] | None = None,
) -> dict[str, Any]:
    client = await Client.connect(
        f"127.0.0.1:{_port(container, '7233/tcp')}", namespace=environment.namespace
    )
    ids = await verify_namespace_scope(client, reviewed_namespaces)
    schedules: list[dict[str, Any]] = []
    async for schedule in await client.list_schedules():
        description = await client.get_schedule_handle(schedule.id).describe()
        if not description.schedule.state.paused:
            raise BackupError("all source Schedules must already be paused")
        schedules.append({"id": schedule.id, "paused": True})
    runs: list[dict[str, Any]] = []
    history_directory = directory / "native-history"
    history_directory.mkdir(mode=0o700)
    async for execution in client.list_workflows():
        if len(runs) >= maximum_runs:
            raise BackupError("native execution inventory exceeds its safety bound")
        handle = client.get_workflow_handle(execution.id, run_id=execution.run_id)
        history = await handle.fetch_history()
        content = history.to_json().encode()
        digest = hashlib.sha256(content).hexdigest()
        path = history_directory / f"{digest}.json"
        path.write_bytes(content)
        path.chmod(0o600)
        runs.append(
            {
                "workflow_id": execution.id,
                "run_id": execution.run_id,
                "status": execution.status.name if execution.status else None,
                "history_sha256": digest,
                "history_file": f"native-history/{digest}.json",
            }
        )
    return {
        "namespace": environment.namespace,
        "namespace_id": ids[environment.namespace],
        **({"reviewed_namespaces": ids} if reviewed_namespaces is not None else {}),
        "schedules": sorted(schedules, key=lambda item: item["id"]),
        "runs": sorted(runs, key=lambda item: (item["workflow_id"], item["run_id"])),
        "inventory_precedes_temporal_stop": True,
    }


def _private_json(path: Path, value: dict[str, Any]) -> None:
    # The parent must already be private; create exclusively, never overwrite.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")
    path.chmod(0o600)


class BackupServiceGuard(Protocol):
    def __call__(
        self, environment: Environment, *, temporal_running: bool = False
    ) -> dict[str, Any]: ...


async def create_backup(
    *,
    output: Path,
    source: Environment,
    stop_owned_temporal: bool,
    guard: BackupServiceGuard | None = None,
    native_run_limit: int = MAX_NATIVE_RUNS,
    reviewed_namespaces: dict[str, str] | None = None,
) -> dict[str, Any]:
    service_guard = guard or _guard
    if reviewed_namespaces is not None and guard is None:
        raise BackupError("a namespace directory requires an explicit verified scope")
    if (
        type(native_run_limit) is not int
        or not 1 <= native_run_limit <= 4096
        or (native_run_limit != MAX_NATIVE_RUNS and guard is None)
    ):
        raise BackupError("extended native media bound requires an explicit verified scope")
    if not stop_owned_temporal:
        raise BackupError("backup requires explicit stop-owned-temporal authorization")
    if await asyncio.to_thread(output.exists):
        raise BackupError("backup output exists; refusing to overwrite")
    before = await asyncio.to_thread(service_guard, source, temporal_running=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    incomplete = Path(tempfile.mkdtemp(prefix=f".{output.name}-incomplete-", dir=output.parent))
    native = await _native_cut(
        source,
        before["temporal"],
        incomplete,
        maximum_runs=native_run_limit,
        reviewed_namespaces=reviewed_namespaces,
    )
    # Exact inspected, owned container only. Keep it stopped until explicit handoff.
    await asyncio.to_thread(_docker, ["stop", "--time", "60", before["temporal"]["id"]])
    sealed = await asyncio.to_thread(service_guard, source)
    await _no_clients(source)
    started = datetime.now(UTC)
    snapshots = {name: await database_snapshot(value) for name, value in source.databases.items()}
    effective = {
        name: await database_snapshot(value, effective_acl=True)
        for name, value in source.databases.items()
    }
    references = await common._artifact_references(source.databases["gridcrew"])
    client = source.client()
    # No implicit source bucket creation during backup.
    await asyncio.to_thread(client.head_bucket, Bucket=source.bucket)
    databases: dict[str, Any] = {}
    for name, value in source.databases.items():
        await asyncio.to_thread(
            _postgres, value=value, tool="pg_dump", directory=incomplete, name=name
        )
        path = incomplete / f"{name}.dump"
        path.chmod(0o600)
        databases[name] = {
            "snapshot": snapshots[name],
            "effective_snapshot": effective[name],
            "archive_file": f"{name}.dump",
            "sha256": common._sha256_file(path),
            "endpoint_fingerprint": common._database_fingerprint(value),
        }
    objects, total = await asyncio.to_thread(
        common._backup_s3, client=client, bucket=source.bucket, directory=incomplete
    )
    for path in (incomplete / "objects").iterdir():
        path.chmod(0o600)
    common._validate_artifact_objects(references, objects)
    await _no_clients(source)
    after = await asyncio.to_thread(service_guard, source)
    if after != sealed:
        raise BackupError("service identity/state changed during the cut")
    for name, value in source.databases.items():
        if await database_snapshot(value) != snapshots[name]:
            raise BackupError("database contents or permissions changed during the cut")
    await asyncio.to_thread(common._verify_restored_s3, client, source.bucket, objects)
    completed = datetime.now(UTC)
    manifest = {
        "schema": SCHEMA,
        "backup_id": str(uuid4()),
        "source_project": source.project,
        "consistency": "verified_all_writers_stopped_temporal_stopped",
        "cut_started_at": started.isoformat(),
        "cut_completed_at": completed.isoformat(),
        "cut_duration_seconds": (completed - started).total_seconds(),
        "databases": databases,
        "native": native,
        "artifact_objects": references,
        "object_store": {
            "endpoint_fingerprint": common._s3_fingerprint(source.endpoint, source.bucket),
            "objects": objects,
            "object_count": len(objects),
            "total_bytes": total,
        },
        "service_images": {
            name: {"image": item["image"], "image_id": item["image_id"]}
            for name, item in sealed.items()
        },
        "source_remains_stopped": True,
        "task_resumption_verified": False,
    }
    _private_json(incomplete / "manifest.json", manifest)
    await asyncio.to_thread(incomplete.rename, output)
    return manifest


def _archive(backup: Path, entry: dict[str, Any]) -> Path:
    name = entry.get("archive_file") or entry.get("history_file")
    if not isinstance(name, str):
        raise BackupError("archive metadata is invalid")
    path = (backup / name).resolve()
    if backup.resolve() not in path.parents or not path.is_file():
        raise BackupError("archive is absent or escaped the private directory")
    expected = entry.get("sha256") or entry.get("history_sha256")
    if not isinstance(expected, str) or common._sha256_file(path) != expected:
        raise BackupError("archive checksum mismatch")
    return path


def load_manifest(backup: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    try:
        data = (backup / "manifest.json").read_bytes()
        if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256:
            raise BackupError("retained manifest checksum differs from the selected cut")
        manifest = json.loads(data)
        if manifest.get("schema") != SCHEMA or set(manifest["databases"]) != set(DATABASE_ROLES):
            raise BackupError("unsupported or incomplete M2 manifest")
        if manifest.get("consistency") != "verified_all_writers_stopped_temporal_stopped":
            raise BackupError("manifest is not a sealed M2 cut")
        for name in DATABASE_ROLES:
            entry = manifest["databases"][name]
            if entry["archive_file"] != f"{name}.dump":
                raise BackupError("database archive name is invalid")
            _archive(backup, entry)
        for entry in manifest["object_store"]["objects"]:
            _archive(backup, entry)
        for entry in manifest["native"]["runs"]:
            _archive(backup, entry)
        if any(not item["paused"] for item in manifest["native"]["schedules"]):
            raise BackupError("manifest contains an enabled Schedule")
        return dict(manifest)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise BackupError("M2 manifest is missing, incomplete or invalid") from error


def require_manifest_source(manifest: dict[str, Any], source: Environment) -> None:
    if (
        source.project != manifest["source_project"]
        or source.namespace != manifest["native"]["namespace"]
    ):
        raise BackupError("source project or namespace differs from the cut")
    for name in DATABASE_ROLES:
        if (
            common._database_fingerprint(source.databases[name])
            != manifest["databases"][name]["endpoint_fingerprint"]
        ):
            raise BackupError("source endpoint identity differs from the cut")
    if (
        common._s3_fingerprint(source.endpoint, source.bucket)
        != manifest["object_store"]["endpoint_fingerprint"]
    ):
        raise BackupError("source object identity differs from the cut")


async def restore_isolated_target(
    *,
    backup: Path,
    manifest: dict[str, Any],
    target: Environment,
    source_networks: set[str],
    expected_snapshots: dict[str, Any],
    service_guard: BackupServiceGuard,
) -> dict[str, Any]:
    """Import verified media and compare the empty target against the cut."""
    if (
        target.project == manifest["source_project"]
        or target.namespace != manifest["native"]["namespace"]
    ):
        raise BackupError("distinct target and original namespace are required")
    target_services = await asyncio.to_thread(service_guard, target)
    for name in SUPPORT | {"temporal", "keycloak"}:
        if name not in manifest["service_images"] or name not in target_services:
            raise BackupError("version-compatible persistent services are not configured")
        if target_services[name]["image_id"] != manifest["service_images"][name]["image_id"]:
            raise BackupError("target persistent service image differs from the backup")
    if source_networks & set(target_services["postgres"]["networks"]):
        raise BackupError("source and target share a Docker network")
    await _no_clients(target)
    for name in DATABASE_ROLES:
        if (
            common._database_fingerprint(target.databases[name])
            == manifest["databases"][name]["endpoint_fingerprint"]
        ):
            raise BackupError("target resolves to a source database")
        if not await _empty_database(target.databases[name]):
            raise BackupError("all four target databases must be empty, including Temporal")
    objects = manifest["object_store"]["objects"]
    if (
        common._s3_fingerprint(target.endpoint, target.bucket)
        == manifest["object_store"]["endpoint_fingerprint"]
    ):
        raise BackupError("target resolves to the source object store")
    target_client = target.client()
    if not await asyncio.to_thread(common._s3_is_empty, target_client, target.bucket):
        raise BackupError("target object bucket must be empty")
    started = datetime.now(UTC)
    await _prepare_empty_gridcrew_acl(
        target.databases["gridcrew"],
        expected_defaults=manifest["databases"]["gridcrew"]["snapshot"]["catalogue_sha256"][
            "defaults"
        ],
    )
    for name, value in target.databases.items():
        await asyncio.to_thread(
            _postgres, value=value, tool="pg_restore", directory=backup, name=name
        )
    await asyncio.to_thread(common._restore_s3, target_client, target.bucket, backup, objects)
    for name in DATABASE_ROLES:
        if (
            await database_snapshot(target.databases[name], effective_acl=True)
            != expected_snapshots[name]
        ):
            raise BackupError("restored data/ownership/ACL/default privileges differ from the cut")
    if (
        await common._artifact_references(target.databases["gridcrew"])
        != manifest["artifact_objects"]
    ):
        raise BackupError("restored Artifact/Evidence linkage differs from the cut")
    await asyncio.to_thread(common._verify_restored_s3, target_client, target.bucket, objects)
    if await asyncio.to_thread(service_guard, target) != target_services:
        raise BackupError("target service identity/state changed during restore")
    membership_seconds = await wait_for_retired_membership(target.databases["temporal"])
    await _no_clients(target)
    if await asyncio.to_thread(service_guard, target) != target_services:
        raise BackupError("a Server/service changed during the native deployment barrier")
    return {
        "schema": SCHEMA,
        "backup_id": manifest["backup_id"],
        "target_project": target.project,
        "started_at": started.isoformat(),
        "completed_at": datetime.now(UTC).isoformat(),
        "persistent_restore_seconds": (datetime.now(UTC) - started).total_seconds(),
        "native_membership_retire_seconds": membership_seconds,
        "four_database_content_and_acl_hashes_verified": True,
        "object_hashes_verified": True,
        "namespace": target.namespace,
        "schedules_must_remain_paused": True,
        "task_resumption_verified": False,
        "business_rto_verified": False,
    }


async def restore_backup(
    *,
    backup: Path,
    source: Environment,
    target: Environment,
    confirmation: str,
    receipt: Path,
    guard: BackupServiceGuard | None = None,
) -> dict[str, Any]:
    if confirmation != CONFIRMATION:
        raise BackupError("restore requires explicit empty-isolated-target confirmation")
    if await asyncio.to_thread(receipt.exists):
        raise BackupError("receipt exists; refusing to overwrite")
    manifest = load_manifest(backup)
    require_manifest_source(manifest, source)
    service_guard = guard or _guard
    sealed_source = await asyncio.to_thread(service_guard, source)
    await _no_clients(source)
    effective_source: dict[str, Any] = {}
    for name in DATABASE_ROLES:
        expected = manifest["databases"][name]
        if await database_snapshot(source.databases[name]) != expected["snapshot"]:
            raise BackupError("source persistent state changed since the cut")
        # The earliest M2 media contains only raw ACLs. Read its effective
        # privileges from the matching quiesced source for target comparison.
        effective_source[name] = await database_snapshot(source.databases[name], effective_acl=True)
        if (
            "effective_snapshot" in expected
            and effective_source[name] != expected["effective_snapshot"]
        ):
            raise BackupError("source effective privileges differ from the cut")
    source_client = source.client()
    objects = manifest["object_store"]["objects"]
    await asyncio.to_thread(common._verify_restored_s3, source_client, source.bucket, objects)
    target_before = await asyncio.to_thread(service_guard, target)
    result = await restore_isolated_target(
        backup=backup,
        manifest=manifest,
        target=target,
        source_networks=set(sealed_source["postgres"]["networks"]),
        expected_snapshots=effective_source,
        service_guard=service_guard,
    )
    for name in DATABASE_ROLES:
        if (
            await database_snapshot(source.databases[name])
            != manifest["databases"][name]["snapshot"]
        ):
            raise BackupError("restore changed the source persistent state")
    await asyncio.to_thread(common._verify_restored_s3, source_client, source.bucket, objects)
    if await asyncio.to_thread(service_guard, source) != sealed_source:
        raise BackupError("source service identity/state changed during restore")
    if await asyncio.to_thread(service_guard, target) != target_before:
        raise BackupError("target service identity/state changed during restore")
    result["completed_at"] = datetime.now(UTC).isoformat()
    result["persistent_restore_seconds"] = (
        datetime.fromisoformat(result["completed_at"])
        - datetime.fromisoformat(result["started_at"])
    ).total_seconds()
    result["source_unchanged_and_stopped"] = True
    receipt.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _private_json(receipt, result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--output", type=Path, required=True)
    backup.add_argument("--stop-owned-temporal", action="store_true")
    restore = sub.add_parser("restore")
    restore.add_argument("--backup", type=Path, required=True)
    restore.add_argument("--receipt", type=Path, required=True)
    restore.add_argument("--confirm", required=True)
    args = parser.parse_args()
    try:
        source = Environment.load("GRIDCREW_M2_BACKUP_")
        if args.command == "backup":
            asyncio.run(
                create_backup(
                    output=args.output, source=source, stop_owned_temporal=args.stop_owned_temporal
                )
            )
        else:
            asyncio.run(
                restore_backup(
                    backup=args.backup,
                    source=source,
                    target=Environment.load("GRIDCREW_M2_RESTORE_"),
                    confirmation=args.confirm,
                    receipt=args.receipt,
                )
            )
    except BackupError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        # Database/SDK exceptions can embed credentials or business payloads.
        print(
            "M2 recovery failed; private resources were retained for investigation", file=sys.stderr
        )
        return 1
    print(
        "M2 persistent-layer operation verified; "
        "business recovery still requires independent checks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
