"""Prepare source-bound private infrastructure and database verification; no external I/O."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml  # type: ignore[import-untyped]

from scripts.m3_database_support import ROOT, write_private
from scripts.m3_runtime_support import (
    PORT_NAMES,
    SECRET_NAMES,
    compose_document,
    host_environment,
    metadata,
    realm_document,
)
from scripts.prepare_m3_database_validation import prepare as prepare_database


def prepare(root: Path, output: Path) -> dict[str, Any]:
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("runtime output must be a new directory with an existing parent")
    if any(parent.is_symlink() for parent in output.parents):
        raise ValueError("runtime output cannot traverse symbolic links")
    root, output = root.resolve(), output.absolute()
    output.mkdir(mode=0o700)
    database = prepare_database(root, output / "database-validation")
    run = secrets.token_hex(6)
    ports: dict[str, int] = {}
    while len(ports) < len(PORT_NAMES):
        port = 20000 + secrets.randbelow(40000)
        if port != database["port"] and port not in ports.values():
            ports[PORT_NAMES[len(ports)]] = port
    private = {name: secrets.token_hex(24) for name in SECRET_NAMES}
    compose = yaml.safe_dump(compose_document(root, output, run, ports), sort_keys=True)
    realm = json.dumps(realm_document(root, ports), ensure_ascii=False, indent=2) + "\n"
    plan = metadata(root, output, run, ports, str(uuid4()))
    plan.update(
        compose_sha256=hashlib.sha256(compose.encode()).hexdigest(),
        realm_sha256=hashlib.sha256(realm.encode()).hexdigest(),
    )
    write_private(output / "compose.runtime.yaml", compose)
    write_private(output / "private.env", "".join(f"{k}={v}\n" for k, v in private.items()))
    write_private(
        output / "host.env",
        "".join(f"{k}={v}\n" for k, v in host_environment(run, ports, private).items()),
    )
    write_private(output / "realm.json", realm)
    # This contains only public template secret references. Keycloak's non-root UID
    # must read the import through its file bind; the host parent remains private 0700.
    (output / "realm.json").chmod(0o644)
    write_private(output / "plan.json", json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare(ROOT, args.output)
    print("Private M3 infrastructure package prepared. No Docker, database or model was contacted.")


if __name__ == "__main__":
    main()
