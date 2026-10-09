"""Only the two explicitly approved expressions extend the existing license policy."""

from __future__ import annotations

import json
import sys
from email.message import Message
from importlib.metadata import PackageMetadata
from pathlib import Path
from typing import cast

import pytest

from scripts import license_gate

PREVIOUS_ALLOWED_LICENSES = {
    "(MIT OR CC0-1.0)",
    "Apache-2.0",
    "Apache-2.0 OR BSD-2-Clause",
    "Apache-2.0 OR BSD-3-Clause",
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
    "PSF-2.0",
    "Python-2.0",
}
APPROVED_EXPRESSIONS = (
    "Apache-2.0 OR MIT",
    "MPL-2.0 AND (Apache-2.0 OR MIT)",
)


def metadata_with(expression: str | None) -> PackageMetadata:
    metadata = Message()
    if expression is not None:
        metadata["License-Expression"] = expression
    metadata["License"] = "MIT License"
    metadata["Classifier"] = "License :: OSI Approved :: MIT License"
    metadata["Classifier"] = "License :: OSI Approved :: Apache Software License"
    return cast(PackageMetadata, metadata)


def test_only_two_approved_expressions_extend_the_allowlist() -> None:
    assert license_gate.ALLOWED_LICENSES == PREVIOUS_ALLOWED_LICENSES | set(APPROVED_EXPRESSIONS)


@pytest.mark.parametrize("expression", (*APPROVED_EXPRESSIONS, "GPL-3.0-only"))
def test_explicit_expression_is_not_replaced_by_mit_fallback(expression: str) -> None:
    assert license_gate.python_license(metadata_with(expression)) == expression


def test_legacy_dual_classifier_fallback_is_unchanged() -> None:
    metadata = Message()
    metadata["Classifier"] = "License :: OSI Approved :: MIT License"
    metadata["Classifier"] = "License :: OSI Approved :: Apache Software License"
    assert license_gate.python_license(cast(PackageMetadata, metadata)) == "MIT OR Apache-2.0"


def test_missing_license_remains_unknown() -> None:
    assert license_gate.python_license(cast(PackageMetadata, Message())) == "UNKNOWN"


@pytest.mark.parametrize("ecosystem", ["node", "python"])
@pytest.mark.parametrize("expression", APPROVED_EXPRESSIONS)
def test_gate_accepts_approved_expression_and_preserves_report(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ecosystem: str,
    expression: str,
) -> None:
    package = {"name": "license-fixture", "version": "1.0.0", "license": expression}
    report: dict[str, list[dict[str, str]]] = {"node": [], "python": []}
    report[ecosystem] = [package]
    monkeypatch.setattr(license_gate, "node_packages", lambda: report["node"])
    monkeypatch.setattr(license_gate, "python_packages", lambda: report["python"])
    output = tmp_path / "licenses" / "report.json"
    monkeypatch.setattr(sys, "argv", ["license_gate.py", "--output", str(output)])

    assert license_gate.main() == 0
    assert json.loads(output.read_text(encoding="utf-8")) == report
    assert "License gate passed:" in capsys.readouterr().out


@pytest.mark.parametrize("ecosystem", ["node", "python"])
@pytest.mark.parametrize(
    "expression",
    [
        "UNKNOWN",
        "",
        "LicenseRef-Unreviewed",
        "GPL-3.0-only",
        "AGPL-3.0-only",
        "MIT OR GPL-3.0-only",
        "Apache-2.0 AND AGPL-3.0-only",
        "MPL-2.0 OR (Apache-2.0 OR MIT)",
        "MPL-2.0 AND (Apache-2.0 OR GPL-3.0-only)",
        "MPL-2.0 AND (Apache-2.0 OR MIT) AND LicenseRef-Unreviewed",
        "Apache-2.0 OR MIT OR LicenseRef-Unreviewed",
    ],
)
def test_gate_rejects_unapproved_expression_without_partial_matching(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    ecosystem: str,
    expression: str,
) -> None:
    package = {"name": "license-fixture", "version": "1.0.0", "license": expression}
    report: dict[str, list[dict[str, str]]] = {"node": [], "python": []}
    report[ecosystem] = [package]
    monkeypatch.setattr(license_gate, "node_packages", lambda: report["node"])
    monkeypatch.setattr(license_gate, "python_packages", lambda: report["python"])
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["license_gate.py", "--output", str(output)])

    assert license_gate.main() == 1
    assert json.loads(output.read_text(encoding="utf-8")) == report
    assert f"{ecosystem}:license-fixture@1.0.0 ({expression})" in capsys.readouterr().out


def test_gate_rejects_mixed_inventory_even_with_both_approved_packages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packages = [
        {"name": "ormsgpack", "version": "1.12.2", "license": APPROVED_EXPRESSIONS[0]},
        {"name": "orjson", "version": "3.12.0", "license": APPROVED_EXPRESSIONS[1]},
        {"name": "unreviewed-fixture", "version": "1.0.0", "license": "UNKNOWN"},
    ]
    monkeypatch.setattr(license_gate, "node_packages", lambda: [])
    monkeypatch.setattr(license_gate, "python_packages", lambda: packages)
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["license_gate.py", "--output", str(output)])

    assert license_gate.main() == 1
    assert json.loads(output.read_text(encoding="utf-8"))["python"] == packages
    stdout = capsys.readouterr().out
    assert "unreviewed-fixture@1.0.0 (UNKNOWN)" in stdout
    assert "orjson@" not in stdout
    assert "ormsgpack@" not in stdout
