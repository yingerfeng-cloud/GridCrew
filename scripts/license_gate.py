"""Generate a third-party license report and reject unapproved license families."""

from __future__ import annotations

import argparse
import json
from importlib.metadata import PackageMetadata, distributions
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "artifacts/licenses/license-report.json"
ALLOWED_LICENSES = {
    "(MIT OR CC0-1.0)",
    "Apache-2.0",
    "Apache-2.0 OR BSD-2-Clause",
    "Apache-2.0 OR BSD-3-Clause",
    # Approved 2026-10-06; conditions: docs/compliance/M3_S0_D02_LICENSE_ADMISSION.md.
    "Apache-2.0 OR MIT",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BlueOak-1.0.0",
    "CC0-1.0",
    "ISC",
    "MIT",
    "MIT-0",
    "MIT AND PSF-2.0",
    "MIT OR Apache-2.0",
    "MPL-2.0",
    # Keep the mandatory MPL conjunct; passing this gate is not distribution clearance.
    "MPL-2.0 AND (Apache-2.0 OR MIT)",
    "PSF-2.0",
    "Python-2.0",
}

DECLARED_LICENSES = {
    "3-Clause BSD License": "BSD-3-Clause",
    "Apache License 2.0": "Apache-2.0",
    "Dual License": "Apache-2.0 OR BSD-3-Clause",
    "MIT License": "MIT",
}
CLASSIFIER_LICENSES = {
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: BSD License": "BSD-3-Clause",
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "License :: OSI Approved :: Python Software Foundation License": "PSF-2.0",
}


def python_license(metadata: PackageMetadata) -> str:
    expression = metadata.get("License-Expression")
    if expression:
        return expression
    declared = metadata.get("License")
    if declared in DECLARED_LICENSES:
        return DECLARED_LICENSES[declared]
    classifiers = {
        CLASSIFIER_LICENSES[classifier]
        for classifier in metadata.get_all("Classifier", [])
        if classifier in CLASSIFIER_LICENSES
    }
    if len(classifiers) == 1:
        return classifiers.pop()
    if classifiers == {"Apache-2.0", "MIT"}:
        return "MIT OR Apache-2.0"
    if classifiers == {"Apache-2.0", "BSD-3-Clause"}:
        return "Apache-2.0 OR BSD-3-Clause"
    return str(declared or "UNKNOWN")


def python_packages() -> list[dict[str, str]]:
    packages = []
    for distribution in distributions():
        name = distribution.metadata.get("Name") or "UNKNOWN"
        if name.startswith("gridcrew-") or name == "gridcrew-workspace":
            continue
        packages.append(
            {
                "name": name,
                "version": distribution.version,
                "license": python_license(distribution.metadata),
            }
        )
    return sorted(packages, key=lambda package: package["name"].casefold())


def node_packages() -> list[dict[str, str]]:
    package_root = ROOT / "node_modules/.pnpm"
    if not package_root.is_dir():
        raise SystemExit("node_modules is missing; run `pnpm install --frozen-lockfile` first")
    packages: dict[tuple[str, str], dict[str, str]] = {}
    for package_json in package_root.glob("*/node_modules/**/package.json"):
        try:
            data: dict[str, Any] = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        name = data.get("name")
        version = data.get("version")
        license_value = data.get("license", "UNKNOWN")
        if isinstance(license_value, dict):
            license_value = license_value.get("type", "UNKNOWN")
        if isinstance(name, str) and isinstance(version, str):
            packages[(name, version)] = {
                "name": name,
                "version": version,
                "license": str(license_value),
            }
    return sorted(packages.values(), key=lambda package: (package["name"], package["version"]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    report = {"node": node_packages(), "python": python_packages()}
    rejected = [
        f"{ecosystem}:{package['name']}@{package['version']} ({package['license']})"
        for ecosystem, packages in report.items()
        for package in packages
        if package["license"] not in ALLOWED_LICENSES
    ]
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if rejected:
        print("License gate failed:")
        for item in rejected:
            print(f"- {item}")
        return 1
    print(
        f"License gate passed: {len(report['node'])} Node and "
        f"{len(report['python'])} Python packages; report={output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
