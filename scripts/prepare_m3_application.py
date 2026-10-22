"""Prepare the one-process local API phase offline over explicit original infrastructure."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from scripts.m3_application_support import metadata
from scripts.m3_database_support import ROOT, write_private


def prepare(
    infrastructure: Path, resources: Path, output: Path, *, root: Path = ROOT
) -> dict[str, Any]:
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("application output must be new with an existing parent")
    if any(parent.is_symlink() for parent in output.parents):
        raise ValueError("application output cannot traverse symbolic links")
    output = output.absolute()
    value = metadata(output, infrastructure.absolute(), resources.absolute(), root=root)
    output.mkdir(mode=0o700)
    write_private(output / "plan.json", json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--infrastructure-plan", type=Path, required=True)
    parser.add_argument("--owned-resources", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.infrastructure_plan, args.owned_resources, args.output)
    print("API preparation plan written offline; no process, service or model was started.")


if __name__ == "__main__":
    main()
