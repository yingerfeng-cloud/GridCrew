"""Continue original intents with the canonical dispatcher; review is offline by default."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
from collections.abc import Sequence
from pathlib import Path

from gridcrew_dispatcher.main import run_dispatcher
from gridcrew_observability.process import run_until_signal

from scripts.m3_local_otlp import local_otlp
from scripts.m3_reference_runtime_package import load, service_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args(argv)
    pack = load(args.plan)
    if not args.run:
        print(
            json.dumps(
                {
                    "status": "prepared_not_dispatched",
                    "plan_sha256": pack.checksum,
                    "original_project": pack.plan["project"],
                    "starts_or_model_calls": 0,
                }
            )
        )
        return 0
    descriptor = os.open(
        pack.directory / "dispatcher.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with local_otlp(pack.directory, "dispatcher", enabled=True) as telemetry:
            settings = service_settings(pack, "api").model_copy(
                update={
                    "service_name": "gridcrew-dispatcher",
                    "otel_exporter_otlp_endpoint": telemetry.endpoint,
                }
            )
            asyncio.run(
                run_until_signal(
                    lambda stop: run_dispatcher(settings, stop=stop, reference_inputs=True)
                )
            )
    finally:
        os.close(descriptor)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
