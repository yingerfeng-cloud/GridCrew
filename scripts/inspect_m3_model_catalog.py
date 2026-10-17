"""Read one approved provider catalog through Model Gateway; generation remains closed."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
from dataclasses import asdict
from pathlib import Path

from gridcrew_config import load_model_gateway_settings
from gridcrew_model_gateway.catalog import BailianCatalogClient

ROOT = Path(__file__).resolve().parents[1]


def _write(directory: int, name: str, body: bytes) -> None:
    descriptor = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(body)


async def inspect(env_file: Path, output_dir: Path) -> dict[str, object]:
    settings = await asyncio.to_thread(load_model_gateway_settings, env_file)
    if settings.calls_enabled or settings.configuration_gaps or settings.bailian_api_key is None:
        raise ValueError("catalog.closed_authorized_configuration_required")
    await asyncio.to_thread(output_dir.mkdir, mode=0o700, parents=True, exist_ok=False)
    directory = os.open(output_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("catalog.private_output_required")
        observation = await BailianCatalogClient().inspect(
            settings.bailian_base_url, settings.bailian_model, settings.bailian_api_key
        )
        report = {
            "schema_version": 1,
            "profile": "gridcrew.model.local-catalog-observation.v1",
            "purpose": "local_configuration_inspection",
            "provider_profile": "bailian_cn_catalog_v1",
            "endpoint": observation.endpoint,
            "model": observation.model,
            "observed_at": observation.observed_at.isoformat(),
            "http_status": observation.http_status,
            "reason_code": observation.reason_code,
            "request_id_checksum": observation.request_id_checksum,
            "body_checksum": observation.body_checksum,
            "body_bytes": len(observation.body) if observation.body is not None else None,
            "details": asdict(observation.details) if observation.details is not None else None,
            "metadata_request_attempts": 1,
            "metadata_http_responses": int(observation.http_status is not None),
            "generation_requests": 0,
            "generation_calls_enabled": False,
            "generation_access_verified": False,
            "billing_verified": False,
            "metadata_query_cost_status": "unknown_not_an_inference_bill",
            "account_access_or_price_Evidence_created": False,
        }
        if observation.body is not None:
            await asyncio.to_thread(_write, directory, "response.bin", observation.body)
        await asyncio.to_thread(
            _write,
            directory,
            "summary.json",
            (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode(),
        )
        return report
    finally:
        os.close(directory)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.m3")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = asyncio.run(inspect(args.env_file, args.output_dir))
    except (OSError, ValueError):
        print(json.dumps({"reason_code": "catalog.local_setup_rejected", "generation_requests": 0}))
        return 2
    print(
        json.dumps(
            {
                "reason_code": report["reason_code"],
                "http_status": report["http_status"],
                "generation_requests": 0,
                "generation_calls_enabled": False,
                "summary_path": str(args.output_dir / "summary.json"),
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["reason_code"] == "catalog.observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
