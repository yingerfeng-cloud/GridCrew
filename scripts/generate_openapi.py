"""Generate the canonical GridCrew OpenAPI document deterministically."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from gridcrew_api.app import create_app
from gridcrew_config import Environment, Settings
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "packages/ts/contracts/openapi.json"


def generated_settings() -> Settings:
    """Use inert values that can never be mistaken for deployable credentials."""

    synthetic_access_key = SecretStr("-".join(("openapi", "access", "key")))
    synthetic_secret = SecretStr("-".join(("openapi", "secret", "key")))
    return Settings(
        env=Environment.TEST,
        service_name="gridcrew-api",
        database_url=SecretStr("postgresql+asyncpg://openapi:openapi@127.0.0.1:5432/openapi"),
        temporal_address="127.0.0.1:7233",
        s3_endpoint="http://127.0.0.1:8333",
        s3_access_key=synthetic_access_key,
        s3_secret_key=synthetic_secret,
        s3_bucket="gridcrew-openapi",
        otel_exporter_otlp_endpoint="http://127.0.0.1:4317",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    schema = create_app(generated_settings()).openapi()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Generated {output.relative_to(ROOT) if output.is_relative_to(ROOT) else output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
