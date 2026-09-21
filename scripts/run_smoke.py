"""Run and validate the M0-only platform smoke workflow through the HTTP API."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from gridcrew_contracts import SmokeWorkflowResult

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(ROOT))

from scripts.verification_support import load_env_file, service_access_token  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the GridCrew M0 platform smoke workflow")
    parser.add_argument(
        "--api-url", default=os.environ.get("GRIDCREW_API_URL", "http://127.0.0.1:8000")
    )
    parser.add_argument("--request-id", type=UUID, default=None)
    parser.add_argument("--fail-tool-attempts", type=int, default=1, choices=range(0, 6))
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(os.environ.get("GRIDCREW_ENV_FILE", ".env")),
    )
    parser.add_argument("--tenant-id")
    return parser.parse_args()


def main() -> int:
    arguments = parse_args()
    request_id = arguments.request_id or uuid4()
    values = load_env_file(arguments.env_file.resolve())
    token = service_access_token(values)
    tenant_id = (
        arguments.tenant_id
        or os.environ.get("GRIDCREW_INTEGRATION_TENANT_ID")
        or values.get("GRIDCREW_LOCAL_TENANT_ID")
    )
    try:
        tenant_id = str(UUID(str(tenant_id)))
    except (TypeError, ValueError) as invalid_tenant:
        raise SystemExit("a valid verification tenant ID is required") from invalid_tenant
    response = httpx.post(
        f"{arguments.api_url.rstrip('/')}/api/v1/system/smoke/temporal",
        json={
            "request_id": str(request_id),
            "fail_tool_attempts": arguments.fail_tool_attempts,
        },
        headers={
            "Authorization": f"Bearer {token}",
            "X-GridCrew-Tenant-ID": tenant_id,
            "X-Correlation-ID": f"gridcrew-smoke-{request_id}",
        },
        timeout=120,
    )
    response.raise_for_status()
    result = SmokeWorkflowResult.model_validate(response.json())
    if not (
        result.database_status == "ok"
        and result.object_store_status == "ok"
        and result.checksum_verified
    ):
        raise SystemExit("Smoke workflow returned an unsuccessful result")
    print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
