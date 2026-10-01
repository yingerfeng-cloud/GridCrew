"""Run exact archived Workflow/contract source, not a relabeled current Worker."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from datetime import timedelta
from pathlib import Path


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--namespace", default="default")
    parser.add_argument("--build", required=True)
    options = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", options.source_commit):
        raise ValueError("compatibility probe requires an exact source commit")
    source_root = await asyncio.to_thread(options.source_root.resolve, strict=True)
    source_dirs = [
        source_root / "packages/py" / name / "src"
        for name in ("contracts", "domain", "temporal_workflows")
    ]
    for directory in reversed(source_dirs):
        sys.path.insert(0, str(directory))

    # Imports must happen after the historical source takes precedence.
    import gridcrew_contracts
    import gridcrew_temporal_workflows.task as task_source
    from gridcrew_temporal_workflows import (
        DATA_CONVERTER,
        TASK_WORKFLOW_TASK_QUEUE,
        DigitalEmployeeTaskWorkflow,
        HumanApprovalWorkflow,
    )
    from gridcrew_worker_agent.lifecycle import run_workers_until_stopped
    from temporalio.client import Client
    from temporalio.worker import Worker

    task_path = await asyncio.to_thread(Path(str(task_source.__file__)).resolve, strict=True)
    contracts_path = await asyncio.to_thread(
        Path(str(gridcrew_contracts.__file__)).resolve, strict=True
    )
    if not task_path.is_relative_to(source_root) or not contracts_path.is_relative_to(source_root):
        raise RuntimeError("probe loaded current code instead of the archived source")
    client = await Client.connect(
        options.address, namespace=options.namespace, data_converter=DATA_CONVERTER
    )
    worker = Worker(
        client,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow],
        build_id=options.build,
        graceful_shutdown_timeout=timedelta(seconds=20),
    )
    print(
        "S6_ARCHIVED_WORKER_READY "
        + json.dumps(
            {
                "commit": options.source_commit,
                "build_id": options.build,
                "task_source_sha256": hashlib.sha256(
                    await asyncio.to_thread(task_path.read_bytes)
                ).hexdigest(),
                "contracts_source_sha256": hashlib.sha256(
                    await asyncio.to_thread(contracts_path.read_bytes)
                ).hexdigest(),
            }
        ),
        flush=True,
    )
    await run_workers_until_stopped([worker])
    print("S6_ARCHIVED_WORKER_DRAINED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
