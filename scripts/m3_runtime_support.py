"""Private, source-bound local infrastructure inputs; imports never contact services."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml  # type: ignore[import-untyped]
from dotenv import dotenv_values

from scripts.m3_database_support import (
    PASSWORDS,
    ROOT,
    migration_head,
    read_private,
    source_fingerprint,
)
from scripts.verify_m3_database import load_pack as load_database_pack

SERVICES = (
    "postgres",
    "keycloak",
    "keycloak-init",
    "temporal-schema",
    "temporal",
    "temporal-namespace",
    "seaweedfs",
)
LONG_SERVICES = frozenset({"postgres", "keycloak", "temporal", "seaweedfs"})
PORT_NAMES = ("postgres", "oidc", "temporal", "s3", "seaweed_master", "api", "web")
SECRET_NAMES = (
    *PASSWORDS,
    "GRIDCREW_S3_ACCESS_KEY",
    "GRIDCREW_S3_SECRET_KEY",
    "GRIDCREW_OIDC_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET",
    "GRIDCREW_KEYCLOAK_ADMIN_PASSWORD",
    "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
    "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
)
PUBLIC_INPUTS = (
    "infra/compose/compose.yaml",
    "infra/postgres/init/001-create-databases.sh",
    "infra/keycloak/gridcrew-local-realm.json",
    "infra/keycloak/initialize.sh",
    "infra/temporal/dynamicconfig/development.yaml",
    "infra/seaweedfs/start.sh",
)
RUN_PATTERN = re.compile(r"[0-9a-f]{12}")
SHA_PATTERN = re.compile(r"[0-9a-f]{64}")
RUNTIME_CONTAINER_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"reference":{{json .Config.Image}},"labels":{{json .Config.Labels}},'
    '"running":{{json .State.Running}},"paused":{{json .State.Paused}},'
    '"exit_code":{{json .State.ExitCode}},"health":{{json (index .State "Health")}},'
    '"ports":{{json .HostConfig.PortBindings}},"network_mode":{{json .HostConfig.NetworkMode}},'
    '"mounts":{{json .Mounts}},"networks":{{json .NetworkSettings.Networks}},'
    '"restart":{{json .HostConfig.RestartPolicy.Name}}}'
)


def runtime_names(run: str) -> dict[str, Any]:
    if not isinstance(run, str) or RUN_PATTERN.fullmatch(run) is None:
        raise ValueError("an exact dedicated M3 infrastructure identity is required")
    project = "gridcrew-m3-runtime-" + run
    return {
        "run": run,
        "project": project,
        "network": project + "-net",
        "containers": {name: project + "-" + name for name in SERVICES},
        "volumes": {
            "postgres-data": project + "-postgres-data",
            "object-data": project + "-object-data",
        },
        "namespace": "gridcrew-m3-" + run,
    }


def labels(run: str) -> dict[str, str]:
    return {"gridcrew.m3.runtime.run": run}


def validate_ports(ports: object) -> dict[str, int]:
    if (
        not isinstance(ports, dict)
        or set(ports) != set(PORT_NAMES)
        or any(type(v) is not int or not 20000 <= v <= 59999 for v in ports.values())
        or len(set(ports.values())) != len(PORT_NAMES)
    ):
        raise ValueError("runtime ports must be distinct explicit nonprivileged loopback ports")
    return ports


def public_sources(root: Path) -> dict[str, str]:
    result = {}
    for name in PUBLIC_INPUTS:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("infrastructure sources must be explicit regular public files")
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def realm_document(root: Path, ports: dict[str, int]) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(
        (root / "infra/keycloak/gridcrew-local-realm.json").read_text()
    )
    if value.get("realm") != "gridcrew-local":
        raise ValueError("the controlled local realm is required")
    web = [c for c in value.get("clients", []) if c.get("clientId") == "gridcrew-web"]
    if len(web) != 1:
        raise ValueError("one controlled local browser client is required")
    web[0]["redirectUris"] = [f"http://127.0.0.1:{ports['api']}/auth/callback"]
    web[0]["webOrigins"] = [f"http://127.0.0.1:{ports['web']}"]
    for client in value.get("clients", []):
        secret = client.get("secret")
        if secret is not None and secret not in {
            "${GRIDCREW_OIDC_CLIENT_SECRET}",
            "${GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET}",
            "${GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET}",
        }:
            raise ValueError("the readable realm import cannot contain literal credentials")
    # Keep only template references in this readable import; actual passwords stay in 0600 env.
    expected_users = {
        "local-admin": (
            "22000000-0000-4000-8000-000000000001",
            "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        ),
        "local-member": (
            "22000000-0000-4000-8000-000000000002",
            "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
        ),
    }
    for username, (subject, variable) in expected_users.items():
        users = [u for u in value.get("users", []) if u.get("username") == username]
        if len(users) != 1 or users[0].get("id") != subject:
            raise ValueError("the original controlled local human mappings are required")
        users[0]["credentials"] = [
            {"type": "password", "value": "${" + variable + "}", "temporary": False}
        ]
    return value


def compose_document(
    root: Path, directory: Path, run: str, ports: dict[str, int]
) -> dict[str, Any]:
    owned = runtime_names(run)
    owned_labels = {
        **labels(run),
        "gridcrew.m3.runtime.package": hashlib.sha256(str(directory).encode()).hexdigest(),
    }
    base = yaml.safe_load((root / "infra/compose/compose.yaml").read_text())
    services: dict[str, Any] = {}
    volume_keys = {"gridcrew-postgres": "postgres-data", "gridcrew-seaweedfs": "object-data"}
    port_values = {
        "postgres": [(ports["postgres"], 5432)],
        "keycloak": [(ports["oidc"], 8080)],
        "temporal": [(ports["temporal"], 7233)],
        "seaweedfs": [(ports["s3"], 8333), (ports["seaweed_master"], 9333)],
    }
    for name in SERVICES:
        service = copy.deepcopy(base["services"][name])
        image = service["image"]
        match = re.fullmatch(r"\$\{[A-Z_]+:-([^}]+)\}@(sha256:[0-9a-f]{64})", image)
        image = match[1] + "@" + match[2] if match else image
        if re.fullmatch(r"[a-zA-Z0-9./_-]+:[a-zA-Z0-9_.-]+@sha256:[0-9a-f]{64}", image) is None:
            raise ValueError(
                "runtime images must retain exact repository tags and reviewed digests"
            )
        if (
            service.get("networks") != ["gridcrew"]
            or service.get("network_mode")
            or service.get("build")
        ):
            raise ValueError("runtime infrastructure must use only the dedicated private network")
        if not set(service.get("depends_on", {})) <= set(SERVICES):
            raise ValueError(
                "infrastructure dependencies must stay inside the reviewed service set"
            )
        service.pop("profiles", None)
        service.update(
            image=image,
            container_name=owned["containers"][name],
            restart="no",
            networks=["private"],
            labels=owned_labels,
        )
        if name in port_values:
            service["ports"] = [f"127.0.0.1:{host}:{target}" for host, target in port_values[name]]
        elif service.get("ports"):
            raise ValueError("unexpected infrastructure host exposure")
        mounts = []
        for mount in service.get("volumes", []):
            parts = mount.split(":")
            if len(parts) == 2 and parts[0] in volume_keys:
                mounts.append(
                    {"type": "volume", "source": volume_keys[parts[0]], "target": parts[1]}
                )
            elif len(parts) == 3 and parts[2] == "ro":
                source = (root / "infra/compose" / parts[0]).resolve()
                if str(source.relative_to(root)) not in PUBLIC_INPUTS:
                    raise ValueError("runtime bind mount is outside the explicit public sources")
                if name == "keycloak":
                    source = directory / "realm.json"
                mounts.append(
                    {"type": "bind", "source": str(source), "target": parts[1], "read_only": True}
                )
            else:
                raise ValueError(
                    "runtime infrastructure cannot use unknown or writable host mounts"
                )
        if mounts:
            service["volumes"] = mounts
        if name == "keycloak":
            service["environment"]["KC_HOSTNAME"] = f"http://127.0.0.1:{ports['oidc']}"
        if name == "temporal-namespace":
            service["environment"]["TEMPORAL_NAMESPACE"] = owned["namespace"]
        services[name] = service
    return {
        "name": owned["project"],
        "services": services,
        "volumes": {
            key: {"name": name, "labels": owned_labels} for key, name in owned["volumes"].items()
        },
        "networks": {
            "private": {"name": owned["network"], "driver": "bridge", "labels": owned_labels}
        },
    }


def host_environment(run: str, ports: dict[str, int], values: dict[str, str]) -> dict[str, str]:
    owned = runtime_names(run)
    issuer = f"http://127.0.0.1:{ports['oidc']}/realms/gridcrew-local"
    host = {
        "GRIDCREW_ENV": "development",
        "GRIDCREW_RUNTIME_PROFILE": "core",
        "GRIDCREW_DATABASE_URL": "postgresql+asyncpg://gridcrew:"
        + values["GRIDCREW_POSTGRES_PASSWORD"]
        + f"@127.0.0.1:{ports['postgres']}/gridcrew",
        "GRIDCREW_MIGRATION_DATABASE_URL": "postgresql+asyncpg://gridcrew_migrator:"
        + values["GRIDCREW_MIGRATION_POSTGRES_PASSWORD"]
        + f"@127.0.0.1:{ports['postgres']}/gridcrew",
        "GRIDCREW_TEMPORAL_ADDRESS": f"127.0.0.1:{ports['temporal']}",
        "GRIDCREW_TEMPORAL_NAMESPACE": owned["namespace"],
        "GRIDCREW_S3_ENDPOINT": f"http://127.0.0.1:{ports['s3']}",
        "GRIDCREW_S3_BUCKET": owned["project"] + "-private",
        "GRIDCREW_S3_ACCESS_KEY": values["GRIDCREW_S3_ACCESS_KEY"],
        "GRIDCREW_S3_SECRET_KEY": values["GRIDCREW_S3_SECRET_KEY"],
        "GRIDCREW_OIDC_ISSUER": issuer,
        "GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT": issuer + "/protocol/openid-connect/auth",
        "GRIDCREW_OIDC_TOKEN_ENDPOINT": issuer + "/protocol/openid-connect/token",
        "GRIDCREW_OIDC_JWKS_URI": issuer + "/protocol/openid-connect/certs",
        "GRIDCREW_OIDC_END_SESSION_ENDPOINT": issuer + "/protocol/openid-connect/logout",
        "GRIDCREW_OIDC_CLIENT_ID": "gridcrew-web",
        "GRIDCREW_OIDC_CLIENT_SECRET": values["GRIDCREW_OIDC_CLIENT_SECRET"],
        "GRIDCREW_OIDC_ENABLE_TEST_PROVIDER": "true",
        "GRIDCREW_OIDC_PROVIDER_MODE": "test-start-dev",
        "GRIDCREW_API_PUBLIC_BASE_URL": f"http://127.0.0.1:{ports['api']}",
        "GRIDCREW_WEB_BASE_URL": f"http://127.0.0.1:{ports['web']}",
        "GRIDCREW_CORS_ORIGINS": f"http://127.0.0.1:{ports['web']}",
        "GRIDCREW_ENABLE_SMOKE_ENDPOINT": "false",
        "GRIDCREW_M3_CALLS_ENABLED": "false",
    }
    return host


def metadata(
    root: Path,
    directory: Path,
    run: str,
    ports: dict[str, int],
    request: str,
    *,
    original_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(request, str) or str(UUID(request)) != request or UUID(request).int == 0:
        raise ValueError("an explicit initialization request identity is required")
    ports = validate_ports(ports)
    if original_source is None:
        source = {
            "source_sha256": source_fingerprint(root),
            "supporting_sources": public_sources(root),
            "migration_head": migration_head(root),
        }
    else:
        source = {
            key: original_source[key]
            for key in ("source_sha256", "supporting_sources", "migration_head")
        }
        if (
            not isinstance(source["source_sha256"], str)
            or SHA_PATTERN.fullmatch(source["source_sha256"]) is None
            or not isinstance(source["supporting_sources"], dict)
            or set(source["supporting_sources"]) != set(PUBLIC_INPUTS)
            or any(
                not isinstance(v, str) or SHA_PATTERN.fullmatch(v) is None
                for v in source["supporting_sources"].values()
            )
            or not isinstance(source["migration_head"], str)
            or re.fullmatch(r"[0-9]{4}_[a-z0-9_]{1,100}", source["migration_head"]) is None
        ):
            raise ValueError("original runtime source bindings are incomplete")
    return {
        "schema_version": 1,
        "status": "prepared_not_started",
        **runtime_names(run),
        "root": str(root),
        "directory": str(directory),
        "ports": ports,
        "services": list(SERVICES),
        **source,
        "initialization_request_id": request,
        "requires_specific_runtime_authorization": True,
        "model_keys_loaded": False,
        "normal_model_calls_enabled": False,
        "calibration_enabled": False,
        "model_run_ready": False,
        "api_or_frontend_started": False,
        "application_workers_started": False,
        "funding": {
            "profile": "m3-acceptance-v1",
            "limits_cny": ["500", "100", "30", "1"],
            "automatically_enroll": False,
            "actual_balances": None,
            "original_canonical_database_proven": False,
        },
        "stop_policy": "stop_exact_containers_preserve_all_volumes_and_facts",
        "database_validation_plan": str(directory / "database-validation/plan.json"),
    }


@dataclass(frozen=True, repr=False)
class RuntimePack:
    directory: Path
    plan: dict[str, Any]
    compose: dict[str, Any]
    private: dict[str, str] = field(repr=False)
    host: dict[str, str] = field(repr=False)
    checksum: str

    def __repr__(self) -> str:
        return f"RuntimePack(project={self.plan['project']!r}, credentials=<private>)"


def load_pack(path: Path, root: Path = ROOT, *, stopping: bool = False) -> RuntimePack:
    directory = path.absolute().parent
    info = directory.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("runtime package requires an owned private directory")
    raw = read_private(path)
    plan = json.loads(raw)
    if not isinstance(plan, dict) or type(plan.get("schema_version")) is not int:
        raise ValueError("runtime package requires its strict schema")
    expected = metadata(
        root.resolve(),
        directory,
        plan["run"],
        plan["ports"],
        plan["initialization_request_id"],
        original_source=plan if stopping else None,
    )
    compose_raw = read_private(directory / "compose.runtime.yaml")
    realm_raw = _read_realm(directory / "realm.json")
    expected["compose_sha256"] = hashlib.sha256(compose_raw.encode()).hexdigest()
    expected["realm_sha256"] = hashlib.sha256(realm_raw.encode()).hexdigest()
    if plan != expected:
        raise ValueError(
            "runtime source, scope or immutable inputs changed; prepare a reviewed package"
        )
    compose = yaml.safe_load(compose_raw)
    if not stopping and (
        compose != compose_document(root, directory, plan["run"], plan["ports"])
        or json.loads(realm_raw) != realm_document(root, plan["ports"])
    ):
        raise ValueError("runtime compose or realm differs from its exact generated inputs")
    values = dotenv_values(
        stream=io.StringIO(read_private(directory / "private.env")), interpolate=False
    )
    if (
        set(values) != set(SECRET_NAMES)
        or any(
            not isinstance(v, str) or re.fullmatch(r"[0-9a-f]{48}", v) is None
            for v in values.values()
        )
        or len(set(values.values())) != len(SECRET_NAMES)
    ):
        raise ValueError("runtime requires distinct fresh local development credentials")
    private = {k: str(v) for k, v in values.items()}
    host = dotenv_values(
        stream=io.StringIO(read_private(directory / "host.env")), interpolate=False
    )
    if host != host_environment(plan["run"], plan["ports"], private):
        raise ValueError("runtime host configuration differs from its exact local endpoints")
    if not stopping:
        database = load_database_pack(directory / "database-validation/plan.json", root)
        if database.plan["port"] in plan["ports"].values():
            raise ValueError("database validation and persistent runtime ports must be distinct")
    return RuntimePack(
        directory,
        plan,
        compose,
        private,
        {k: str(v) for k, v in host.items()},
        hashlib.sha256(raw.encode()).hexdigest(),
    )


def _read_realm(path: Path) -> str:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o644
        or info.st_size > 65536
    ):
        raise ValueError(
            "generated nonsecret realm import requires one owned readable regular file"
        )
    return path.read_text()
