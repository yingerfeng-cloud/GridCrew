"""Discover the exact required PostgreSQL case scope without running fixtures or tests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.m3_database_support import DATABASE_MODULES, write_private


class Collection:
    def __init__(self, output: Path) -> None:
        self.output = output

    def pytest_collection_finish(self, session: Any) -> None:
        write_private(
            self.output,
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "collected_only",
                    "collected": [item.nodeid for item in session.items],
                },
                indent=2,
            )
            + "\n",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return int(
        pytest.main(
            [*DATABASE_MODULES, "--collect-only", "-q", "-p", "pytest_asyncio.plugin"],
            plugins=[Collection(args.output)],
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
