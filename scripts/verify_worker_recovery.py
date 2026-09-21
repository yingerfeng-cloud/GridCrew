"""Verify a waiting Workflow completes after the Tool Worker is restored."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import load_env_file, service_access_token  # noqa: E402

COMPOSE_FILE = ROOT / "infra/compose/compose.yaml"


def compose_command(env_file: Path, *arguments: str) -> list[str]:
    return [
        "docker",
        "compose",
        "--env-file",
        str(env_file),
        "-f",
        str(COMPOSE_FILE),
        "--profile",
        "core",
        "--profile",
        "observability",
        "--profile",
        "web",
        *arguments,
    ]


def compose(env_file: Path, *arguments: str) -> None:
    subprocess.run(compose_command(env_file, *arguments), cwd=ROOT, check=True)


def smoke_request(api_url: str, token: str, tenant_id: str, result: dict[str, Any]) -> None:
    request_id = uuid4()
    body = json.dumps({"request_id": str(request_id), "fail_tool_attempts": 0}).encode()
    request = urllib.request.Request(  # noqa: S310 - loopback URL supplied by the test runner
        f"{api_url.rstrip('/')}/api/v1/system/smoke/temporal",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "X-GridCrew-Tenant-ID": tenant_id,
            "X-Correlation-ID": f"worker-recovery-{request_id}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
        result.update(json.loads(response.read()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--api-url", default=os.environ.get("GRIDCREW_API_URL", "http://127.0.0.1:8000")
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(os.environ.get("GRIDCREW_ENV_FILE", ROOT / ".env")),
    )
    parser.add_argument("--tenant-id")
    args = parser.parse_args()
    env_file = args.env_file.resolve()
    if not env_file.is_file():
        raise SystemExit(f"Environment file is missing: {env_file}")
    values = load_env_file(env_file)
    token = service_access_token(values)
    tenant_id = (
        args.tenant_id
        or os.environ.get("GRIDCREW_INTEGRATION_TENANT_ID")
        or values.get("GRIDCREW_LOCAL_TENANT_ID")
    )
    try:
        tenant_id = str(UUID(str(tenant_id)))
    except (TypeError, ValueError) as invalid_tenant:
        raise SystemExit("a valid verification tenant ID is required") from invalid_tenant

    result: dict[str, Any] = {}
    error: list[Exception] = []

    def execute() -> None:
        try:
            smoke_request(args.api_url, token, tenant_id, result)
        except Exception as caught:  # pragma: no cover - reported by the integration runner
            error.append(caught)

    compose(env_file, "stop", "worker-tool")
    thread = threading.Thread(target=execute, daemon=True)
    try:
        thread.start()
        time.sleep(5)
        if not thread.is_alive():
            raise RuntimeError("Smoke request finished before the Tool Worker was restored")
        compose(env_file, "start", "worker-tool")
        thread.join(timeout=120)
        if thread.is_alive():
            raise TimeoutError("Smoke request did not recover after the Tool Worker restarted")
        if error:
            raise error[0]
        if not (
            result.get("database_status") == "ok"
            and result.get("object_store_status") == "ok"
            and result.get("checksum_verified") is True
        ):
            raise RuntimeError(f"Recovered workflow returned an invalid result: {result}")
        print(
            json.dumps(
                {
                    "workflow_id": result["workflow_id"],
                    "run_id": result["run_id"],
                    "recovered": True,
                },
                indent=2,
            )
        )
        return 0
    finally:
        compose(env_file, "start", "worker-tool")


if __name__ == "__main__":
    raise SystemExit(main())
