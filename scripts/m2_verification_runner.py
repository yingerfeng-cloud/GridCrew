"""Private, owned execution primitives for the S7 M2 verifier; no success shortcut."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from scripts import verify_m1 as platform
from scripts.m2_verification_results import playwright_result, pytest_result
from scripts.m2_verification_scope import VERIFICATION_PROJECT
from scripts.verification_support import load_env_file, merged_environment, service_access_token
from scripts.verify_m2_persistence_restore import ROOT, _port, compose, values, write_environment

FIXED_PORTS = (8000, 5173)
OBSERVABILITY_PORTS = (
    "GRIDCREW_M2_DR_OTLP_GRPC_PORT",
    "GRIDCREW_M2_DR_OTLP_HTTP_PORT",
    "GRIDCREW_M2_DR_OTEL_METRICS_PORT",
    "GRIDCREW_M2_DR_OTEL_HEALTH_PORT",
    "GRIDCREW_M2_DR_JAEGER_PORT",
)
APP_SERVICES = (
    "web",
    "api",
    "dispatcher",
    "event-publisher",
    "worker-agent",
    "worker-tool",
    "worker-artifact",
)
OBSERVABILITY_SERVICES = ("temporal-ui", "jaeger", "otel-collector")
LABEL = re.compile(r"[a-z][a-z0-9-]{0,63}")


def require_free_ports(ports: Sequence[int]) -> None:
    if len(set(ports)) != len(ports) or any(not 1024 <= port <= 65535 for port in ports):
        raise RuntimeError("M2 verification ports must be unique and unprivileged")
    connections = []
    try:
        for port in ports:
            connection = socket.socket()
            connections.append(connection)
            try:
                connection.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(
                    f"M2 verification loopback port {port} is already occupied"
                ) from error
    finally:
        for connection in connections:
            connection.close()


def docker_inventory() -> dict[str, Any]:
    ids = subprocess.check_output(["docker", "ps", "-aq"], timeout=15).decode().split()
    if not ids:
        return {}
    template = (
        '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
        '"running":{{json .State.Running}},"paused":{{json .State.Paused}},'
        '"started":{{json .State.StartedAt}},"restarts":{{json .RestartCount}}}'
    )
    output = subprocess.check_output(["docker", "inspect", "--format", template, *ids], timeout=30)
    rows = [json.loads(line) for line in output.decode().splitlines()]
    return {row["id"]: row for row in rows}


def verify_preexisting_containers(before: Mapping[str, Any]) -> None:
    after = docker_inventory()
    if any(after.get(identifier) != row for identifier, row in before.items()):
        raise RuntimeError("preexisting container identity or running state changed during M2 gate")


def docker_resource_inventory() -> dict[str, Any]:
    """Inspect every resource without exposing container environments or volume options."""
    inventories: dict[str, Any] = {"containers": docker_inventory()}
    for kind in ("volume", "network"):
        identifiers = subprocess.check_output(["docker", kind, "ls", "-q"], timeout=15)
        names = identifiers.decode().split()
        rows: dict[str, Any] = {}
        if names:
            scope = (
                '"project":{{json (index .Labels "com.docker.compose.project")}},'
                '"name":{{json .Name}},"driver":{{json .Driver}}'
            )
            template = "{" + scope
            if kind == "network":
                template += (
                    ',"id":{{json .Id}},"subnets":{{json .IPAM.Config}},'
                    '"containers":{{json .Containers}}'
                )
            template += "}"
            output = subprocess.check_output(
                ["docker", kind, "inspect", "--format", template, *names], timeout=30
            )
            for line in output.decode().splitlines():
                row = json.loads(line)
                identifier = row["id"] if kind == "network" else row["name"]
                if identifier in rows:
                    raise RuntimeError("Docker resource inventory contains duplicate identities")
                rows[identifier] = row
        inventories[kind + "s"] = rows
    return inventories


def verify_preexisting_resources(before: Mapping[str, Any]) -> None:
    """Final gate only after owned cleanup: no loss, mutation, or leaked new resource."""
    if set(before) != {"containers", "volumes", "networks"}:
        raise RuntimeError("M2 resource gate requires the complete before inventory")
    after = docker_resource_inventory()
    if after != before:
        changed = [kind for kind in after if after[kind] != before[kind]]
        raise RuntimeError("M2 resource inventory changed: " + ", ".join(changed))


class SourceStack:
    """Always mint a new source; never consume a user-selected project or environment."""

    def __init__(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="gridcrew-m2-verify-"))
        self.directory.chmod(0o700)
        self.project = f"gridcrew-m2-verify-{uuid4().hex[:12]}"
        self.configured = values(self.project)
        self.configured.update({name: _port() for name in OBSERVABILITY_PORTS})
        keycloak_port = self.configured["GRIDCREW_M2_DR_KEYCLOAK_PORT"]
        issuer = f"http://127.0.0.1:{keycloak_port}/realms/gridcrew-local"
        self.configured.update(
            {
                "GRIDCREW_M2_DR_API_PORT": "8000",
                "GRIDCREW_M2_DR_WEB_PORT": "5173",
                "GRIDCREW_API_PUBLIC_BASE_URL": "http://127.0.0.1:8000",
                "GRIDCREW_WEB_BASE_URL": "http://127.0.0.1:5173",
                "GRIDCREW_OIDC_ISSUER": issuer,
                "GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT": issuer + "/protocol/openid-connect/auth",
                "GRIDCREW_OIDC_END_SESSION_ENDPOINT": issuer + "/protocol/openid-connect/logout",
            }
        )
        self.env_file = self.directory / "source.env"
        self.configured["GRIDCREW_ENV_FILE"] = str(self.env_file)
        write_environment(self.env_file, self.configured)
        self.results: list[dict[str, Any]] = []
        self.created = False

    @staticmethod
    def _owned_configuration(directory: Path) -> tuple[Path, Path, dict[str, str], str]:
        if directory.is_symlink():
            raise RuntimeError("M2 retry refuses a symlink source directory")
        directory = directory.resolve()
        env_file = directory / "source.env"
        if (
            not directory.name.startswith("gridcrew-m2-verify-")
            or not directory.is_dir()
            or directory.stat().st_mode & 0o077
            or not env_file.is_file()
            or env_file.is_symlink()
            or env_file.stat().st_mode & 0o077
        ):
            raise RuntimeError("M2 retry requires an owned private source configuration")
        configured = load_env_file(env_file)
        project = configured.get("GRIDCREW_COMPOSE_PROJECT_NAME", "")
        if (
            not VERIFICATION_PROJECT.fullmatch(project)
            or Path(configured.get("GRIDCREW_ENV_FILE", "")).resolve() != env_file
            or configured.get("GRIDCREW_ENV") != "test"
        ):
            raise RuntimeError("M2 retry source ownership or test environment differs")
        return directory, env_file, configured, project

    @classmethod
    def resume_prerequisites(cls, directory: Path) -> SourceStack:
        """Reuse only this verifier's healthy failed browser prerequisite source."""
        directory, env_file, configured, project = cls._owned_configuration(directory)
        ids = (
            subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
                timeout=15,
            )
            .decode()
            .split()
        )
        if len(ids) != 7:
            raise RuntimeError("M2 retry prerequisite service inventory differs")
        template = (
            '{"labels":{{json .Config.Labels}},"running":{{json .State.Running}},'
            '"paused":{{json .State.Paused}},"exit_code":{{json .State.ExitCode}},'
            '"restarts":{{json .RestartCount}},'
            '"health":{{with index .State "Health"}}{{json .Status}}{{else}}"none"{{end}},'
            '"ports":{{json .NetworkSettings.Ports}}}'
        )
        rows = [
            json.loads(line)
            for line in subprocess.check_output(
                ["docker", "inspect", "--format", template, *ids], timeout=30
            )
            .decode()
            .splitlines()
        ]
        expected = {
            "postgres": ("5432/tcp", "GRIDCREW_POSTGRES_PORT"),
            "seaweedfs": ("8333/tcp", "GRIDCREW_S3_PORT"),
            "keycloak": ("8080/tcp", "GRIDCREW_M2_DR_KEYCLOAK_PORT"),
            "temporal": ("7233/tcp", "GRIDCREW_M2_DR_TEMPORAL_PORT"),
        }
        completed = {"temporal-schema", "keycloak-init", "temporal-namespace"}
        found: set[str] = set()
        for row in rows:
            labels = row["labels"]
            service = labels.get("com.docker.compose.service")
            if labels.get("com.docker.compose.project") != project or service in found:
                raise RuntimeError("M2 retry container ownership differs")
            found.add(service)
            if row["paused"] or row["restarts"]:
                raise RuntimeError("M2 retry prerequisite restart or pause differs")
            if service in expected:
                internal, key = expected[service]
                bindings = row["ports"].get(internal)
                if (
                    not row["running"]
                    or row["health"] != "healthy"
                    or not isinstance(bindings, list)
                    or len(bindings) != 1
                    or bindings[0].get("HostIp") != "127.0.0.1"
                    or bindings[0].get("HostPort") != configured[key]
                ):
                    raise RuntimeError("M2 retry prerequisite health or port differs")
            elif service in completed:
                if row["running"] or row["exit_code"] != 0:
                    raise RuntimeError("M2 retry initializer result differs")
            else:
                raise RuntimeError("M2 retry has an unexpected service")
        if found != set(expected) | completed:
            raise RuntimeError("M2 retry prerequisite inventory is incomplete")
        instance = cls.__new__(cls)
        instance.directory = directory
        instance.env_file = env_file
        instance.configured = configured
        instance.project = project
        instance.results = []
        instance.created = True
        return instance

    @classmethod
    def resume_running_source(cls, directory: Path) -> SourceStack:
        """Attach only the exact healthy source whose application is already up."""
        return cls._resume_full_source(directory, app_running=True)

    @classmethod
    def resume_stopped_source(cls, directory: Path) -> SourceStack:
        """Attach only this source after its application pollers were stopped."""
        return cls._resume_full_source(directory, app_running=False)

    @classmethod
    def _resume_full_source(cls, directory: Path, *, app_running: bool) -> SourceStack:
        directory, env_file, configured, project = cls._owned_configuration(directory)
        ids = (
            subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
                timeout=15,
            )
            .decode()
            .split()
        )
        support = {
            "postgres",
            "seaweedfs",
            "keycloak",
            "temporal",
            *OBSERVABILITY_SERVICES,
        }
        running = support | (set(APP_SERVICES) if app_running else set())
        stopped = set() if app_running else set(APP_SERVICES)
        completed = {"temporal-schema", "keycloak-init", "temporal-namespace", "migrate"}
        if len(ids) != len(running | stopped | completed):
            raise RuntimeError("M2 running source service inventory differs")
        template = (
            '{"labels":{{json .Config.Labels}},"running":{{json .State.Running}},'
            '"paused":{{json .State.Paused}},"exit_code":{{json .State.ExitCode}},'
            '"restarts":{{json .RestartCount}},'
            '"health":{{with index .State "Health"}}{{json .Status}}{{else}}"none"{{end}},'
            '"ports":{{json .NetworkSettings.Ports}}}'
        )
        rows = [
            json.loads(line)
            for line in subprocess.check_output(
                ["docker", "inspect", "--format", template, *ids], timeout=30
            )
            .decode()
            .splitlines()
        ]
        ports = {
            "postgres": (("5432/tcp", "GRIDCREW_POSTGRES_PORT"),),
            "seaweedfs": (("8333/tcp", "GRIDCREW_S3_PORT"),),
            "keycloak": (("8080/tcp", "GRIDCREW_M2_DR_KEYCLOAK_PORT"),),
            "temporal": (("7233/tcp", "GRIDCREW_M2_DR_TEMPORAL_PORT"),),
            "api": (("8000/tcp", "GRIDCREW_M2_DR_API_PORT"),),
            "web": (("4173/tcp", "GRIDCREW_M2_DR_WEB_PORT"),),
            "temporal-ui": (("8080/tcp", "GRIDCREW_M2_DR_TEMPORAL_UI_PORT"),),
            "jaeger": (("16686/tcp", "GRIDCREW_M2_DR_JAEGER_PORT"),),
            "otel-collector": (
                ("4317/tcp", "GRIDCREW_M2_DR_OTLP_GRPC_PORT"),
                ("4318/tcp", "GRIDCREW_M2_DR_OTLP_HTTP_PORT"),
                ("8889/tcp", "GRIDCREW_M2_DR_OTEL_METRICS_PORT"),
                ("13133/tcp", "GRIDCREW_M2_DR_OTEL_HEALTH_PORT"),
            ),
        }
        found: set[str] = set()
        for row in rows:
            labels = row["labels"]
            service = labels.get("com.docker.compose.service")
            if (
                labels.get("com.docker.compose.project") != project
                or service in found
                or service not in running | stopped | completed
                or row["paused"]
                or row["restarts"]
            ):
                raise RuntimeError("M2 running source ownership or restart differs")
            found.add(service)
            if service in running:
                if not row["running"] or row["health"] != "healthy":
                    raise RuntimeError("M2 running source service is not healthy")
                for internal, key in ports.get(service, ()):
                    bindings = row["ports"].get(internal)
                    if (
                        not isinstance(bindings, list)
                        or len(bindings) != 1
                        or bindings[0].get("HostIp") != "127.0.0.1"
                        or bindings[0].get("HostPort") != configured[key]
                    ):
                        raise RuntimeError("M2 running source port differs")
            elif service in stopped:
                # The Vite preview container has no graceful-stop contract; a
                # Compose SIGKILL after TERM is observable but never accepted
                # for the three Workflow Workers or dispatcher/publisher/API.
                allowed_exit = {0, 137} if service == "web" else {0}
                if row["running"] or row["exit_code"] not in allowed_exit:
                    raise RuntimeError("M2 source application did not stop cleanly")
            elif row["running"] or row["exit_code"] != 0:
                raise RuntimeError("M2 running source initializer failed")
        if found != running | stopped | completed:
            raise RuntimeError("M2 running source service inventory is incomplete")
        instance = cls.__new__(cls)
        instance.directory = directory
        instance.env_file = env_file
        instance.configured = configured
        instance.project = project
        instance.results = []
        instance.created = True
        return instance

    def preflight(self) -> None:
        if not VERIFICATION_PROJECT.fullmatch(self.project):
            raise RuntimeError("M2 source project ownership differs")
        for resource in ("container", "volume", "network"):
            command = ["docker", resource, "ls", "-q"]
            if resource == "container":
                command.append("-a")
            command.extend(["--filter", f"label=com.docker.compose.project={self.project}"])
            if subprocess.check_output(command, timeout=15).strip():
                raise RuntimeError("new M2 verification requires no preexisting project resources")
        dynamic = [
            int(self.configured[name])
            for name in (
                "GRIDCREW_POSTGRES_PORT",
                "GRIDCREW_S3_PORT",
                "GRIDCREW_SEAWEED_MASTER_PORT",
                "GRIDCREW_M2_DR_TEMPORAL_PORT",
                "GRIDCREW_M2_DR_KEYCLOAK_PORT",
                "GRIDCREW_M2_DR_TEMPORAL_UI_PORT",
                *OBSERVABILITY_PORTS,
            )
        ]
        require_free_ports([*FIXED_PORTS, *dynamic])

    def compose(self, *arguments: str) -> None:
        if not self.created:
            self.preflight()
            self.created = True
        started = time.monotonic()
        try:
            compose(
                self.env_file,
                self.configured,
                "--profile",
                "observability",
                "--profile",
                "web",
                *arguments,
                timeout_seconds=900,
                inherit_gridcrew=False,
            )
        except Exception:
            self.results.append(
                {
                    "label": "compose",
                    "arguments": list(arguments),
                    "exit_code": 1,
                    "seconds": round(time.monotonic() - started, 3),
                }
            )
            raise
        self.results.append(
            {
                "label": "compose",
                "arguments": list(arguments),
                "exit_code": 0,
                "seconds": round(time.monotonic() - started, 3),
            }
        )

    def start_prerequisites(self) -> None:
        self.compose(
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            "240",
            "postgres",
            "seaweedfs",
            "keycloak",
            "temporal",
        )
        self.compose("up", "-d", "--no-deps", "keycloak-init", "temporal-namespace")
        for service in ("keycloak-init", "temporal-namespace"):
            identifiers = (
                subprocess.check_output(
                    [
                        "docker",
                        "ps",
                        "-aq",
                        "--filter",
                        f"label=com.docker.compose.project={self.project}",
                        "--filter",
                        f"label=com.docker.compose.service={service}",
                    ],
                    timeout=15,
                )
                .decode()
                .split()
            )
            if len(identifiers) != 1:
                raise RuntimeError(f"M2 initializer identity differs: {service}")
            exit_code = (
                subprocess.check_output(["docker", "wait", identifiers[0]], timeout=240)
                .decode()
                .strip()
            )
            if exit_code != "0":
                raise RuntimeError(f"M2 initializer failed: {service}")

    def stop_app(self) -> None:
        self.compose("stop", *APP_SERVICES)

    def environment(self) -> dict[str, str]:
        token = service_access_token(self.configured, allow_existing=False)
        environment = platform.integration_environment(
            self.configured,
            postgres_port=int(self.configured["GRIDCREW_POSTGRES_PORT"]),
            token=token,
            project=self.project,
            inherit_gridcrew=False,
        )
        environment.update(
            {
                "GRIDCREW_M2_VERIFICATION_PROJECT": self.project,
                "GRIDCREW_TEST_TEMPORAL_ADDRESS": (
                    f"127.0.0.1:{self.configured['GRIDCREW_M2_DR_TEMPORAL_PORT']}"
                ),
                "GRIDCREW_TEST_KEYCLOAK_URL": (
                    f"http://127.0.0.1:{self.configured['GRIDCREW_M2_DR_KEYCLOAK_PORT']}"
                ),
                "GRIDCREW_TEST_OTLP_ENDPOINT": (
                    f"http://127.0.0.1:{self.configured['GRIDCREW_M2_DR_OTLP_GRPC_PORT']}"
                ),
                "GRIDCREW_TEST_OTEL_METRICS_URL": (
                    f"http://127.0.0.1:{self.configured['GRIDCREW_M2_DR_OTEL_METRICS_PORT']}/metrics"
                ),
                "GRIDCREW_TEST_JAEGER_URL": (
                    f"http://127.0.0.1:{self.configured['GRIDCREW_M2_DR_JAEGER_PORT']}"
                ),
                "GRIDCREW_PLAYWRIGHT_DIRECT_VITE": "true",
                "PYTEST_ADDOPTS": "",
            }
        )
        return environment

    def run(
        self,
        label: str,
        command: Sequence[str],
        *,
        environment: Mapping[str, str],
        timeout_seconds: int = 3600,
    ) -> None:
        if not LABEL.fullmatch(label) or timeout_seconds < 1:
            raise RuntimeError("invalid M2 gate label")
        print(f"M2 gate: {label}; full output remains in private media", flush=True)
        started = time.monotonic()
        log = self.directory / f"{label}.log"
        descriptor = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        timed_out = False
        with os.fdopen(descriptor, "wb") as output:
            try:
                completed = subprocess.run(
                    command,
                    cwd=ROOT,
                    env=dict(environment),
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=timeout_seconds,
                )
                exit_code: int | None = completed.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = None
        result = {
            "label": label,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "seconds": round(time.monotonic() - started, 3),
            "private_log_name": log.name,
            "private_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        }
        self.results.append(result)
        if timed_out:
            raise RuntimeError(f"M2 gate {label} timed out; private media retained")
        if exit_code:
            raise RuntimeError(f"M2 gate {label} failed ({exit_code}); private media retained")

    def pytest(
        self,
        label: str,
        files: Sequence[str],
        *,
        environment: Mapping[str, str],
        selection: Sequence[str] = (),
    ) -> dict[str, Any]:
        if (not files and not selection) or not LABEL.fullmatch(label):
            raise RuntimeError("M2 pytest requires a registered group or explicit selection")
        if selection and list(selection) != ["-m", "not integration and not e2e"]:
            raise RuntimeError("M2 pytest only allows the complete nonintegration selection")
        result_path = self.directory / f"{label}.json"
        self.run(
            label,
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "--tb=short",
                "--show-capture=no",
                "-x",
                "-p",
                "scripts.pytest_no_skip",
                "-p",
                "scripts.pytest_m2_results",
                *(
                    ["-p", "pytest_asyncio.plugin"]
                    if environment.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
                    else []
                ),
                "--m2-result-file",
                str(result_path),
                "--basetemp",
                str(self.directory / f"{label}-pytest"),
                *selection,
                *files,
            ],
            environment={
                **merged_environment(environment, inherit_gridcrew=False),
                "PYTEST_ADDOPTS": "",
            },
        )
        result = pytest_result(result_path, files)
        self.results[-1]["pytest"] = result
        return result

    def playwright(
        self,
        label: str,
        specs: Sequence[str],
        *,
        environment: Mapping[str, str],
    ) -> dict[str, Any]:
        if not LABEL.fullmatch(label) or not specs or len(set(specs)) != len(specs):
            raise RuntimeError("M2 browser gate requires a distinct registered spec group")
        for spec in specs:
            if not re.fullmatch(r"[a-z0-9-]+\.spec\.ts", spec):
                raise RuntimeError("M2 browser gate refuses an unregistered spec path")
            if not (ROOT / "tests/e2e" / spec).is_file():
                raise RuntimeError(f"M2 browser gate is missing required spec: {spec}")
        print(f"M2 browser gate: {label}; full output remains in private media", flush=True)
        json_path = self.directory / f"{label}.json"
        error_path = self.directory / f"{label}.stderr.log"
        output_dir = self.directory / f"{label}-artifacts"
        started = time.monotonic()
        json_descriptor = os.open(json_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        error_descriptor = os.open(error_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        timed_out = False
        with (
            os.fdopen(json_descriptor, "wb") as stdout,
            os.fdopen(error_descriptor, "wb") as stderr,
        ):
            try:
                completed = subprocess.run(
                    [
                        str(ROOT / "apps/web/node_modules/.bin/playwright"),
                        "test",
                        "-c",
                        "playwright.config.ts",
                        *specs,
                        "--workers=1",
                        "--retries=0",
                        "--forbid-only",
                        "--fail-on-flaky-tests",
                        "--reporter=json",
                        "--output",
                        str(output_dir),
                    ],
                    cwd=ROOT,
                    env={**merged_environment(environment, inherit_gridcrew=False), "CI": "1"},
                    stdout=stdout,
                    stderr=stderr,
                    check=False,
                    timeout=900,
                )
                exit_code: int | None = completed.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = None
        record: dict[str, Any] = {
            "label": label,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "seconds": round(time.monotonic() - started, 3),
            "private_log_name": error_path.name,
            "private_log_sha256": hashlib.sha256(error_path.read_bytes()).hexdigest(),
            "private_report_name": json_path.name,
            "private_report_sha256": hashlib.sha256(json_path.read_bytes()).hexdigest(),
        }
        self.results.append(record)
        if timed_out or exit_code != 0:
            raise RuntimeError(
                f"M2 browser gate {label} failed or timed out; private media retained"
            )
        result = playwright_result(json_path, specs)
        record["playwright"] = result
        return result
