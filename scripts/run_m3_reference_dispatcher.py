"""Continue original intents with the canonical dispatcher; review is offline by default."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY
from gridcrew_dispatcher.main import run_dispatcher
from gridcrew_observability.process import run_until_signal
from gridcrew_persistence.evaluation_dispatch_scope import DispatchScope, EvaluationDispatchScope
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope

from scripts.m3_local_otlp import local_otlp
from scripts.m3_reference_runtime_package import load, service_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--run", action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--evaluation-run-id", type=UUID)
    scope.add_argument("--sandbox-only", action="store_true")
    scope.add_argument("--sandbox-task-id", type=UUID)
    parser.add_argument("--batch-size", type=int, choices=range(1, 21))
    parser.add_argument("--poll-interval-seconds", type=float, choices=(0.5, 1, 2, 5, 10, 30))
    args = parser.parse_args(argv)
    if args.evaluation_run_id is not None and args.evaluation_run_id.int == 0:
        parser.error("evaluation Run identity must be non-nil")
    if args.sandbox_task_id is not None and args.sandbox_task_id.int == 0:
        parser.error("sandbox Task identity must be non-nil")
    pack = load(args.plan)
    selection: DispatchScope | None = (
        EvaluationDispatchScope(UUID(pack.plan["tenant_id"]), args.evaluation_run_id)
        if args.evaluation_run_id is not None
        else None
    )
    if args.sandbox_only or args.sandbox_task_id is not None:
        selection = SandboxDispatchScope(UUID(pack.plan["tenant_id"]), args.sandbox_task_id)
    if not args.run:
        print(
            json.dumps(
                {
                    "status": "prepared_not_dispatched",
                    "plan_sha256": pack.checksum,
                    "original_project": pack.plan["project"],
                    "starts_or_model_calls": 0,
                    "evaluation_run_id": str(selection.run_id)
                    if isinstance(selection, EvaluationDispatchScope)
                    else None,
                    "sandbox_only": isinstance(selection, SandboxDispatchScope),
                    "sandbox_task_id": str(selection.task_id)
                    if isinstance(selection, SandboxDispatchScope) and selection.task_id is not None
                    else None,
                    "evaluation_dispatch_policy": EVALUATION_DISPATCH_POLICY.document(),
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
                    **(
                        {"event_publisher_batch_size": args.batch_size}
                        if args.batch_size is not None
                        else {}
                    ),
                    **(
                        {"event_publisher_poll_interval_seconds": args.poll_interval_seconds}
                        if args.poll_interval_seconds is not None
                        else {}
                    ),
                }
            )
            asyncio.run(
                run_until_signal(
                    lambda stop: run_dispatcher(
                        settings, stop=stop, reference_inputs=True, evaluation_scope=selection
                    )
                )
            )
    finally:
        os.close(descriptor)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
