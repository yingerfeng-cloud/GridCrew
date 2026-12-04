"""Initialize or check M3 model configuration without issuing model requests."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from gridcrew_config import load_model_gateway_settings
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]


def initialize(path: Path) -> None:
    """Never overwrite credentials or follow an existing destination symlink."""

    template = (ROOT / ".env.m3.example").read_bytes()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(template)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "check"])
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env.m3")
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.env_file)
            print(json.dumps({"created": True, "mode": "0600", "model_calls": 0}))
            return 0
        settings = load_model_gateway_settings(args.env_file)
    except (OSError, ValueError) as error:
        # Do not render raw ValidationError inputs, file contents or credentials.
        if isinstance(error, ValidationError):
            fields = sorted({str(item["loc"][0]) for item in error.errors(include_input=False)})
            reason = {"category": "invalid_model_configuration", "fields": fields}
        else:
            reason = {"category": "private_environment_file_unavailable_or_invalid"}
        print(json.dumps({"settings_valid": False, "reason": reason, "model_calls": 0}))
        return 2
    status = settings.safe_status()
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0 if status["configuration_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
