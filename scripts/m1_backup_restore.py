"""Create and restore an M1 coordinated PostgreSQL/S3 backup.

Credentials are read from environment variables and are never accepted as CLI
arguments or written to the manifest. The caller must stop API writes, the event
publisher, and Keycloak before backup, then explicitly attest that this happened.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import boto3  # type: ignore[import-untyped]
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

MANIFEST_SCHEMA_VERSION = 1
EMPTY_TARGET_CONFIRMATION = "RESTORE_TO_EMPTY_ISOLATED_TARGET"
DEFAULT_POSTGRES_IMAGE = (
    "postgres:18.4-bookworm@sha256:882236b897e39051d2368c5ccc6cda944904723506b2dfc97f2a8f5bc9afa382"
)
MAX_OBJECTS = 100_000


class BackupError(RuntimeError):
    pass


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise BackupError(f"required environment variable is missing: {name}")
    return value


def _optional_environment(primary: str, fallback: str) -> str:
    return os.environ.get(primary) or _required_environment(fallback)


def _async_database_url(value: str) -> str:
    if value.startswith("postgresql+asyncpg://"):
        return value
    if value.startswith("postgresql://"):
        return value.replace("postgresql://", "postgresql+asyncpg://", 1)
    raise BackupError("backup database URLs must use PostgreSQL")


def _database_fingerprint(value: str) -> str:
    parsed = make_url(_async_database_url(value))
    descriptor = f"{parsed.host}:{parsed.port or 5432}/{parsed.database}"
    return hashlib.sha256(descriptor.encode()).hexdigest()


def _s3_fingerprint(endpoint: str, bucket: str) -> str:
    normalized = f"{endpoint.rstrip('/')}|{bucket}"
    return hashlib.sha256(normalized.encode()).hexdigest()


def _database_engine(value: str) -> AsyncEngine:
    return create_async_engine(_async_database_url(value), pool_pre_ping=True)


async def _database_inventory(value: str) -> dict[str, object]:
    engine = _database_engine(value)
    try:
        async with engine.connect() as connection:
            table_names = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_table_names(schema="public")
            )
            counts: dict[str, int] = {}
            for table_name in sorted(table_names):
                quoted = table_name.replace('"', '""')
                count = await connection.scalar(
                    text(
                        f'SELECT count(*) FROM "{quoted}"'  # noqa: S608
                    )
                )
                counts[table_name] = int(count or 0)
            schema_version = None
            if "alembic_version" in table_names:
                schema_version = await connection.scalar(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                )
        return {
            "schema_version": str(schema_version) if schema_version is not None else None,
            "table_count": len(table_names),
            "row_counts": counts,
        }
    finally:
        await engine.dispose()


async def _database_is_empty(value: str) -> bool:
    inventory = await _database_inventory(value)
    return inventory["table_count"] == 0


async def _artifact_references(value: str) -> list[dict[str, object]]:
    engine = _database_engine(value)
    try:
        async with engine.connect() as connection:
            table_names = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_table_names(schema="public")
            )
            if "artifact_versions" not in table_names:
                return []
            rows = (
                await connection.execute(
                    text(
                        "SELECT object_key, checksum, size_bytes FROM artifact_versions "
                        "WHERE storage_status = 'available' ORDER BY object_key"
                    )
                )
            ).all()
            return [
                {
                    "key": str(row.object_key),
                    "sha256": str(row.checksum),
                    "size_bytes": row.size_bytes,
                }
                for row in rows
            ]
    finally:
        await engine.dispose()


def _postgres_connection(value: str) -> URL:
    parsed = make_url(_async_database_url(value))
    if not parsed.host or not parsed.database or not parsed.username or parsed.password is None:
        raise BackupError("database URL must include host, database, username, and password")
    return parsed


def _docker_host(host: str) -> str:
    return "host.docker.internal" if host in {"127.0.0.1", "localhost", "::1"} else host


def _postgres_client_command(
    *,
    database_url: str,
    tool: str,
    archive_directory: Path,
    archive_name: str,
    docker_network: str | None,
) -> tuple[list[str], dict[str, str]]:
    parsed = _postgres_connection(database_url)
    command = [
        "docker",
        "run",
        "--rm",
        "--add-host",
        "host.docker.internal:host-gateway",
        "-e",
        "PGPASSWORD",
        "-v",
        f"{archive_directory.resolve()}:/backup",
    ]
    if docker_network:
        command.extend(("--network", docker_network))
    command.extend(
        (
            os.environ.get("GRIDCREW_POSTGRES_CLIENT_IMAGE", DEFAULT_POSTGRES_IMAGE),
            tool,
            "--host",
            _docker_host(parsed.host or ""),
            "--port",
            str(parsed.port or 5432),
            "--username",
            parsed.username or "",
            "--dbname",
            parsed.database or "",
            "--no-owner",
            "--no-privileges",
        )
    )
    if tool == "pg_dump":
        command.extend(("--format=custom", f"--file=/backup/{archive_name}"))
    elif tool == "pg_restore":
        command.extend(("--exit-on-error", f"/backup/{archive_name}"))
    else:
        raise AssertionError(f"unsupported PostgreSQL client tool: {tool}")
    environment = dict(os.environ)
    environment["PGPASSWORD"] = parsed.password or ""
    return command, environment


def _run_postgres_client(
    *,
    database_url: str,
    tool: str,
    archive_directory: Path,
    archive_name: str,
    docker_network: str | None,
) -> None:
    command, environment = _postgres_client_command(
        database_url=database_url,
        tool=tool,
        archive_directory=archive_directory,
        archive_name=archive_name,
        docker_network=docker_network,
    )
    completed = subprocess.run(
        command,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode:
        raise BackupError(f"{tool} failed with exit code {completed.returncode}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _s3_client(endpoint: str, access_key: str, secret_key: str) -> Any:
    local = urlsplit(endpoint).hostname in {"127.0.0.1", "::1", "localhost"}
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            retries={"mode": "standard", "max_attempts": 3},
            proxies={} if local else None,
        ),
    )


def _ensure_bucket(client: Any, bucket: str) -> None:
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as error:
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status != 404:
            raise
        client.create_bucket(Bucket=bucket)


def _s3_is_empty(client: Any, bucket: str) -> bool:
    _ensure_bucket(client, bucket)
    response = client.list_objects_v2(Bucket=bucket, MaxKeys=1)
    return int(response.get("KeyCount", 0)) == 0


def _list_s3_objects(client: Any, bucket: str) -> list[dict[str, object]]:
    objects: list[dict[str, object]] = []
    continuation: str | None = None
    while True:
        arguments: dict[str, object] = {"Bucket": bucket, "MaxKeys": 1000}
        if continuation:
            arguments["ContinuationToken"] = continuation
        response = client.list_objects_v2(**arguments)
        for item in response.get("Contents", []):
            key = item.get("Key")
            if not isinstance(key, str):
                raise BackupError("S3 returned an object without a string key")
            objects.append({"key": key, "size": int(item.get("Size", 0))})
            if len(objects) > MAX_OBJECTS:
                raise BackupError(f"backup exceeds the {MAX_OBJECTS} object safety limit")
        if not response.get("IsTruncated"):
            return objects
        continuation = response.get("NextContinuationToken")
        if not isinstance(continuation, str):
            raise BackupError("S3 pagination did not provide a continuation token")


def _backup_s3(*, client: Any, bucket: str, directory: Path) -> tuple[list[dict[str, object]], int]:
    object_directory = directory / "objects"
    object_directory.mkdir()
    entries: list[dict[str, object]] = []
    total_bytes = 0
    for summary in _list_s3_objects(client, bucket):
        key = str(summary["key"])
        response = client.get_object(Bucket=bucket, Key=key)
        payload = bytes(response["Body"].read())
        digest = hashlib.sha256(payload).hexdigest()
        content_path = object_directory / f"{digest}.bin"
        if not content_path.exists():
            content_path.write_bytes(payload)
        metadata = response.get("Metadata") or {}
        entries.append(
            {
                "key": key,
                "size_bytes": len(payload),
                "sha256": digest,
                "content_type": str(response.get("ContentType") or "application/octet-stream"),
                "metadata": ({"sha256": str(metadata["sha256"])} if metadata.get("sha256") else {}),
                "archive_file": f"objects/{digest}.bin",
            }
        )
        total_bytes += len(payload)
    return sorted(entries, key=lambda entry: str(entry["key"])), total_bytes


def _validate_artifact_objects(
    artifact_references: Sequence[Mapping[str, object]],
    objects: Sequence[Mapping[str, object]],
) -> None:
    by_key = {str(entry.get("key")): entry for entry in objects}
    for reference in artifact_references:
        key = str(reference.get("key"))
        entry = by_key.get(key)
        if entry is None:
            raise BackupError(f"available ArtifactVersion object is missing from S3: {key}")
        if entry.get("sha256") != reference.get("sha256"):
            raise BackupError(f"available ArtifactVersion checksum differs from S3: {key}")
        if entry.get("size_bytes") != reference.get("size_bytes"):
            raise BackupError(f"available ArtifactVersion size differs from S3: {key}")
    for entry in objects:
        path = entry.get("archive_file")
        if not isinstance(path, str) or not path.startswith("objects/"):
            raise BackupError("S3 manifest contains an invalid archive path")


def _write_json(path: Path, value: Mapping[str, object]) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


async def create_backup(
    *, output: Path, environment_id: str, writes_stopped: bool, docker_network: str | None
) -> dict[str, object]:
    if not writes_stopped:
        raise BackupError(
            "backup requires --writes-stopped after API, publisher, and Keycloak stop"
        )
    if not environment_id.strip():
        raise BackupError("source environment ID is required")
    if await asyncio.to_thread(output.exists):
        raise BackupError("backup output already exists; refusing to overwrite it")
    await asyncio.to_thread(output.parent.mkdir, parents=True, exist_ok=True)
    source_gridcrew_url = _required_environment("GRIDCREW_BACKUP_GRIDCREW_DATABASE_URL")
    source_keycloak_url = _required_environment("GRIDCREW_BACKUP_KEYCLOAK_DATABASE_URL")
    endpoint = _optional_environment("GRIDCREW_BACKUP_S3_ENDPOINT", "GRIDCREW_S3_ENDPOINT")
    access_key = _optional_environment("GRIDCREW_BACKUP_S3_ACCESS_KEY", "GRIDCREW_S3_ACCESS_KEY")
    secret_key = _optional_environment("GRIDCREW_BACKUP_S3_SECRET_KEY", "GRIDCREW_S3_SECRET_KEY")
    bucket = _optional_environment("GRIDCREW_BACKUP_S3_BUCKET", "GRIDCREW_S3_BUCKET")
    started = datetime.now(UTC)
    incomplete = Path(tempfile.mkdtemp(prefix=f".{output.name}-incomplete-", dir=output.parent))
    try:
        gridcrew_inventory, keycloak_inventory, artifact_references = await asyncio.gather(
            _database_inventory(source_gridcrew_url),
            _database_inventory(source_keycloak_url),
            _artifact_references(source_gridcrew_url),
        )
        await asyncio.to_thread(
            _run_postgres_client,
            database_url=source_gridcrew_url,
            tool="pg_dump",
            archive_directory=incomplete,
            archive_name="gridcrew.dump",
            docker_network=docker_network,
        )
        await asyncio.to_thread(
            _run_postgres_client,
            database_url=source_keycloak_url,
            tool="pg_dump",
            archive_directory=incomplete,
            archive_name="keycloak.dump",
            docker_network=docker_network,
        )
        client = _s3_client(endpoint, access_key, secret_key)
        _ensure_bucket(client, bucket)
        object_entries, total_bytes = await asyncio.to_thread(
            _backup_s3, client=client, bucket=bucket, directory=incomplete
        )
        _validate_artifact_objects(artifact_references, object_entries)
        completed = datetime.now(UTC)
        manifest: dict[str, object] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "backup_id": str(uuid4()),
            "source_environment_id": environment_id,
            "consistency": "coordinated_writes_stopped",
            "started_at": started.isoformat(),
            "completed_at": completed.isoformat(),
            "duration_seconds": round((completed - started).total_seconds(), 3),
            "databases": {
                "gridcrew": {
                    **gridcrew_inventory,
                    "artifact_objects": artifact_references,
                    "endpoint_fingerprint": _database_fingerprint(source_gridcrew_url),
                    "archive_file": "gridcrew.dump",
                    "sha256": _sha256_file(incomplete / "gridcrew.dump"),
                },
                "keycloak": {
                    **keycloak_inventory,
                    "endpoint_fingerprint": _database_fingerprint(source_keycloak_url),
                    "archive_file": "keycloak.dump",
                    "sha256": _sha256_file(incomplete / "keycloak.dump"),
                },
            },
            "object_store": {
                "endpoint_fingerprint": _s3_fingerprint(endpoint, bucket),
                "object_count": len(object_entries),
                "total_bytes": total_bytes,
                "objects": object_entries,
            },
            "excluded": [
                "credentials_and_private_keys",
                "temporal_business_history_not_in_m1_scope",
            ],
        }
        _write_json(incomplete / "manifest.json", manifest)
        await asyncio.to_thread(incomplete.rename, output)
        return manifest
    except Exception:
        shutil.rmtree(incomplete, ignore_errors=True)
        raise


def _load_manifest(backup: Path) -> dict[str, object]:
    try:
        manifest = json.loads((backup / "manifest.json").read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise BackupError("backup manifest is missing or invalid") from error
    if not isinstance(manifest, dict) or manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise BackupError("unsupported backup manifest schema")
    return manifest


def _manifest_section(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise BackupError(f"manifest section is invalid: {name}")
    return value


def _verify_archive_files(backup: Path, manifest: Mapping[str, object]) -> None:
    databases = _manifest_section(manifest.get("databases"), "databases")
    for name in ("gridcrew", "keycloak"):
        database = _manifest_section(databases.get(name), f"databases.{name}")
        archive_file = database.get("archive_file")
        expected = database.get("sha256")
        if not isinstance(archive_file, str) or not isinstance(expected, str):
            raise BackupError(f"database archive metadata is invalid: {name}")
        path = backup / archive_file
        if not path.is_file() or _sha256_file(path) != expected:
            raise BackupError(f"database archive checksum mismatch: {name}")
    object_store = _manifest_section(manifest.get("object_store"), "object_store")
    objects = object_store.get("objects")
    if not isinstance(objects, list):
        raise BackupError("object manifest is invalid")
    for raw_entry in objects:
        entry = _manifest_section(raw_entry, "object_store.objects[]")
        archive_file = entry.get("archive_file")
        expected = entry.get("sha256")
        if not isinstance(archive_file, str) or not archive_file.startswith("objects/"):
            raise BackupError("object archive path is invalid")
        path = (backup / archive_file).resolve()
        if backup.resolve() not in path.parents or not path.is_file():
            raise BackupError("object archive escaped the backup directory")
        if not isinstance(expected, str) or _sha256_file(path) != expected:
            raise BackupError("object archive checksum mismatch")


def _restore_s3(client: Any, bucket: str, backup: Path, entries: Sequence[object]) -> None:
    for raw_entry in entries:
        entry = _manifest_section(raw_entry, "object_store.objects[]")
        key = entry.get("key")
        archive_file = entry.get("archive_file")
        content_type = entry.get("content_type")
        metadata = entry.get("metadata")
        if (
            not isinstance(key, str)
            or not isinstance(archive_file, str)
            or not isinstance(content_type, str)
            or not isinstance(metadata, dict)
        ):
            raise BackupError("object restore metadata is invalid")
        payload = (backup / archive_file).read_bytes()
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=payload,
            ContentType=content_type,
            Metadata={str(name): str(value) for name, value in metadata.items()},
        )


def _verify_restored_s3(client: Any, bucket: str, entries: Sequence[object]) -> None:
    actual = _list_s3_objects(client, bucket)
    if len(actual) != len(entries):
        raise BackupError("restored object count differs from the manifest")
    for raw_entry in entries:
        entry = _manifest_section(raw_entry, "object_store.objects[]")
        key = entry.get("key")
        expected = entry.get("sha256")
        if not isinstance(key, str) or not isinstance(expected, str):
            raise BackupError("object verification metadata is invalid")
        response = client.get_object(Bucket=bucket, Key=key)
        actual_checksum = hashlib.sha256(bytes(response["Body"].read())).hexdigest()
        if actual_checksum != expected:
            raise BackupError(f"restored object checksum mismatch: {key}")


async def restore_backup(
    *,
    backup: Path,
    target_environment_id: str,
    confirmation: str,
    receipt: Path,
    docker_network: str | None,
) -> dict[str, object]:
    if confirmation != EMPTY_TARGET_CONFIRMATION:
        raise BackupError(f"restore requires --confirm {EMPTY_TARGET_CONFIRMATION}")
    manifest = _load_manifest(backup)
    source_environment = manifest.get("source_environment_id")
    if not target_environment_id.strip() or target_environment_id == source_environment:
        raise BackupError("restore target must be a distinct, named environment")
    if await asyncio.to_thread(receipt.exists):
        raise BackupError("restore receipt already exists; refusing to overwrite it")
    _verify_archive_files(backup, manifest)

    target_gridcrew_url = _required_environment("GRIDCREW_RESTORE_GRIDCREW_DATABASE_URL")
    target_keycloak_url = _required_environment("GRIDCREW_RESTORE_KEYCLOAK_DATABASE_URL")
    endpoint = _required_environment("GRIDCREW_RESTORE_S3_ENDPOINT")
    access_key = _required_environment("GRIDCREW_RESTORE_S3_ACCESS_KEY")
    secret_key = _required_environment("GRIDCREW_RESTORE_S3_SECRET_KEY")
    bucket = _required_environment("GRIDCREW_RESTORE_S3_BUCKET")

    databases = _manifest_section(manifest.get("databases"), "databases")
    source_gridcrew = _manifest_section(databases.get("gridcrew"), "databases.gridcrew")
    source_keycloak = _manifest_section(databases.get("keycloak"), "databases.keycloak")
    if _database_fingerprint(target_gridcrew_url) == source_gridcrew.get("endpoint_fingerprint"):
        raise BackupError("GridCrew restore target resolves to the source database")
    if _database_fingerprint(target_keycloak_url) == source_keycloak.get("endpoint_fingerprint"):
        raise BackupError("Keycloak restore target resolves to the source database")
    object_store = _manifest_section(manifest.get("object_store"), "object_store")
    if _s3_fingerprint(endpoint, bucket) == object_store.get("endpoint_fingerprint"):
        raise BackupError("object restore target resolves to the source bucket")

    gridcrew_empty, keycloak_empty = await asyncio.gather(
        _database_is_empty(target_gridcrew_url), _database_is_empty(target_keycloak_url)
    )
    if not gridcrew_empty or not keycloak_empty:
        raise BackupError("restore databases must contain no user tables")
    client = _s3_client(endpoint, access_key, secret_key)
    if not await asyncio.to_thread(_s3_is_empty, client, bucket):
        raise BackupError("restore object bucket must be empty")

    started = datetime.now(UTC)
    await asyncio.to_thread(
        _run_postgres_client,
        database_url=target_gridcrew_url,
        tool="pg_restore",
        archive_directory=backup,
        archive_name="gridcrew.dump",
        docker_network=docker_network,
    )
    await asyncio.to_thread(
        _run_postgres_client,
        database_url=target_keycloak_url,
        tool="pg_restore",
        archive_directory=backup,
        archive_name="keycloak.dump",
        docker_network=docker_network,
    )
    entries = object_store.get("objects")
    if not isinstance(entries, list):
        raise BackupError("object manifest is invalid")
    await asyncio.to_thread(_restore_s3, client, bucket, backup, entries)

    restored_gridcrew, restored_keycloak, restored_artifacts = await asyncio.gather(
        _database_inventory(target_gridcrew_url),
        _database_inventory(target_keycloak_url),
        _artifact_references(target_gridcrew_url),
    )
    for name, restored, source in (
        ("gridcrew", restored_gridcrew, source_gridcrew),
        ("keycloak", restored_keycloak, source_keycloak),
    ):
        if restored.get("row_counts") != source.get("row_counts"):
            raise BackupError(f"restored {name} row counts differ from the manifest")
        if restored.get("schema_version") != source.get("schema_version"):
            raise BackupError(f"restored {name} schema version differs from the manifest")
    await asyncio.to_thread(_verify_restored_s3, client, bucket, entries)
    source_artifacts = source_gridcrew.get("artifact_objects")
    if restored_artifacts != source_artifacts:
        raise BackupError("restored ArtifactVersion object references differ from the manifest")
    completed = datetime.now(UTC)
    result: dict[str, object] = {
        "schema_version": 1,
        "backup_id": manifest.get("backup_id"),
        "target_environment_id": target_environment_id,
        "started_at": started.isoformat(),
        "completed_at": completed.isoformat(),
        "duration_seconds": round((completed - started).total_seconds(), 3),
        "gridcrew_schema_version": restored_gridcrew.get("schema_version"),
        "gridcrew_row_counts": restored_gridcrew.get("row_counts"),
        "keycloak_table_count": restored_keycloak.get("table_count"),
        "object_count": len(entries),
        "object_checksums_verified": True,
        "credential_values_written_to_manifest": False,
        "temporal_business_history_restored": False,
    }
    await asyncio.to_thread(receipt.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(_write_json, receipt, result)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    backup = subparsers.add_parser("backup", help="create a coordinated M1 backup")
    backup.add_argument("--output", type=Path, required=True)
    backup.add_argument("--environment-id", required=True)
    backup.add_argument("--writes-stopped", action="store_true")
    backup.add_argument("--docker-network")
    restore = subparsers.add_parser("restore", help="restore into an empty isolated target")
    restore.add_argument("--backup", type=Path, required=True)
    restore.add_argument("--target-environment-id", required=True)
    restore.add_argument("--confirm", required=True)
    restore.add_argument("--receipt", type=Path, required=True)
    restore.add_argument("--docker-network")
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        if arguments.command == "backup":
            manifest = asyncio.run(
                create_backup(
                    output=arguments.output,
                    environment_id=arguments.environment_id,
                    writes_stopped=arguments.writes_stopped,
                    docker_network=arguments.docker_network,
                )
            )
            print(f"Backup complete: {manifest['backup_id']} -> {arguments.output}")
        else:
            result = asyncio.run(
                restore_backup(
                    backup=arguments.backup,
                    target_environment_id=arguments.target_environment_id,
                    confirmation=arguments.confirm,
                    receipt=arguments.receipt,
                    docker_network=arguments.docker_network,
                )
            )
            print(f"Restore verified: {result['backup_id']} -> {arguments.receipt}")
    except BackupError as error:
        raise SystemExit(str(error)) from error
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
