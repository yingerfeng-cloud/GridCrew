"""Exact first-party read-codec lock continuation; no external adoption or runtime grant."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from scripts.verify_m3_s0_design_freeze import (
    LOCK_ARCHIVE,
    LOCK_EXTENSION,
    READER_LOCK_EXTENSION,
    ROOT,
    WORKER_READ_CODEC_LOCK_ARCHIVE,
    WORKER_READ_CODEC_LOCK_EXTENSION,
    verify,
)
from tests.test_m3_design_freeze import frozen_copy as frozen_copy


def _receipt(root: Path, *, refresh_base: bool = False) -> dict[str, object]:
    path = root / WORKER_READ_CODEC_LOCK_EXTENSION
    value: dict[str, object] = json.loads(path.read_text())
    current = (root / "uv.lock").read_bytes()
    value.update(
        implementation_bytes=len(current), implementation_sha256=sha256(current).hexdigest()
    )
    if refresh_base:
        before = (root / WORKER_READ_CODEC_LOCK_ARCHIVE).read_bytes()
        value.update(base_bytes=len(before), base_sha256=sha256(before).hexdigest())
    path.write_text(json.dumps(value))
    return value


def _package(content: str, name: str, change: str) -> str:
    start = content.index(f'\nname = "{name}"\n')
    end = content.find("\n[[package]]", start)
    end = len(content) if end == -1 else end
    original = content[start:end]
    if change == "removed_edge":
        revised = original.replace('    { name = "gridcrew-model-gateway" },\n', "", 1)
    elif change == "removed_metadata":
        revised = original.replace(
            '    { name = "gridcrew-model-gateway", editable = "packages/py/model_gateway" },\n',
            "",
            1,
        )
    elif change == "source":
        revised = original.replace(
            'name = "gridcrew-model-gateway", editable = "packages/py/model_gateway"',
            'name = "gridcrew-model-gateway", editable = "packages/py/unapproved"',
            1,
        )
    else:
        revised = original.replace(
            "dependencies = [", 'dependencies = [\n    { name = "unapproved" },', 1
        )
    assert revised != original
    return content[:start] + revised + content[end:]


def test_archived_base_exactly_matches_previous_recorded_implementation() -> None:
    before = (ROOT / WORKER_READ_CODEC_LOCK_ARCHIVE).read_bytes()
    previous = json.loads((ROOT / READER_LOCK_EXTENSION).read_text())
    receipt = json.loads((ROOT / WORKER_READ_CODEC_LOCK_EXTENSION).read_text())
    assert len(before) == previous["implementation_bytes"] == receipt["base_bytes"]
    assert sha256(before).hexdigest() == previous["implementation_sha256"] == receipt["base_sha256"]
    assert receipt["scope"] == "planned_first_party_worker_read_codec_only"
    assert verify(ROOT) == []


def test_previous_lock_and_current_four_field_delta_are_both_supported(frozen_copy: Path) -> None:
    assert verify(frozen_copy) == []
    (frozen_copy / "uv.lock").write_bytes(
        (frozen_copy / WORKER_READ_CODEC_LOCK_ARCHIVE).read_bytes()
    )
    # Recovery of the unchanged prior lock must not require a fabricated new receipt.
    (frozen_copy / WORKER_READ_CODEC_LOCK_EXTENSION).unlink()
    assert verify(frozen_copy) == []


@pytest.mark.parametrize("name", ["gridcrew-worker-tool", "gridcrew-worker-artifact"])
@pytest.mark.parametrize("change", ["removed_edge", "removed_metadata", "source", "extra_edge"])
def test_only_the_two_complete_existing_workspace_codec_edges_are_admitted(
    frozen_copy: Path, name: str, change: str
) -> None:
    lock = frozen_copy / "uv.lock"
    lock.write_text(_package(lock.read_text(), name, change))
    _receipt(frozen_copy)
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "change",
    [
        "external_version",
        "external_source",
        "external_hash",
        "third_party_package",
        "extra_workspace_package",
        "other_worker_edge",
        "header_bool",
        "header_float",
        "header_revision",
        "gateway_source",
    ],
)
def test_coherently_rehashed_receipt_cannot_admit_any_unplanned_lock_change(
    frozen_copy: Path, change: str
) -> None:
    lock = frozen_copy / "uv.lock"
    original = text = lock.read_text()
    if change == "external_version":
        text = text.replace(
            'name = "httpx"\nversion = "0.28.1"', 'name = "httpx"\nversion = "0.28.2"', 1
        )
    elif change == "external_source":
        text = text.replace(
            'registry = "https://pypi.org/simple"',
            'registry = "https://unapproved.invalid/simple"',
            1,
        )
    elif change == "external_hash":
        offset = text.index('hash = "sha256:') + len('hash = "sha256:')
        text = text[:offset] + ("1" if text[offset] == "0" else "0") + text[offset + 1 :]
    elif change in {"third_party_package", "extra_workspace_package"}:
        source = (
            'registry = "https://pypi.org/simple"'
            if change == "third_party_package"
            else 'editable = "packages/py/unapproved"'
        )
        text += (
            '\n[[package]]\nname = "unapproved-package"\nversion = "0.0.0"\n'
            f"source = {{ {source} }}\n"
        )
    elif change == "other_worker_edge":
        text = _package(text, "gridcrew-worker-agent", "extra_edge")
    elif change == "header_bool":
        text = text.replace("version = 1\n", "version = true\n", 1)
    elif change == "header_float":
        text = text.replace("version = 1\n", "version = 1.0\n", 1)
    elif change == "header_revision":
        text = text.replace("revision = 3\n", "revision = 4\n", 1)
    else:
        text = text.replace(
            'source = { editable = "packages/py/model_gateway" }',
            'source = { editable = "packages/py/unapproved" }',
            1,
        )
    assert text != original
    lock.write_text(text)
    _receipt(frozen_copy)
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "change",
    [
        "schema_bool",
        "schema_float",
        "size_float",
        "scope",
        "base_path",
        "implementation_path",
        "extra",
        "duplicate",
        "missing",
    ],
)
def test_extension_receipt_is_exact_typed_complete_and_unambiguous(
    frozen_copy: Path, change: str
) -> None:
    path = frozen_copy / WORKER_READ_CODEC_LOCK_EXTENSION
    document = json.loads(path.read_text())
    if change == "schema_bool":
        document["schema_version"] = True
    elif change == "schema_float":
        document["schema_version"] = 1.0
    elif change == "size_float":
        document["implementation_bytes"] = float(document["implementation_bytes"])
    elif change == "scope":
        document["scope"] = "all_first_party_and_external"
    elif change == "base_path":
        document["base_path"] = "unapproved.lock"
    elif change == "implementation_path":
        document["implementation_path"] = "unapproved.lock"
    elif change == "extra":
        document["allow_other_changes"] = True
    elif change == "missing":
        del document["base_sha256"]
    if change == "duplicate":
        raw = json.dumps(document)
        path.write_text(raw[:-1] + ',"schema_version":1}')
    else:
        path.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "change", ["base_bytes", "coherent_forgery", "original_archive", "historical_receipt"]
)
def test_new_base_cannot_bypass_any_original_archive_or_prior_strict_extension(
    frozen_copy: Path, change: str
) -> None:
    archive = frozen_copy / WORKER_READ_CODEC_LOCK_ARCHIVE
    if change == "base_bytes":
        archive.write_bytes(archive.read_bytes() + b" ")
        _receipt(frozen_copy, refresh_base=True)
    elif change == "coherent_forgery":
        for path in (archive, frozen_copy / "uv.lock"):
            raw = path.read_text()
            changed = raw.replace(
                'name = "httpx"\nversion = "0.28.1"', 'name = "httpx"\nversion = "0.28.2"', 1
            )
            assert changed != raw
            path.write_text(changed)
        previous_path = frozen_copy / READER_LOCK_EXTENSION
        previous = json.loads(previous_path.read_text())
        previous.update(
            implementation_bytes=len(archive.read_bytes()),
            implementation_sha256=sha256(archive.read_bytes()).hexdigest(),
        )
        previous_path.write_text(json.dumps(previous))
        _receipt(frozen_copy, refresh_base=True)
    elif change == "original_archive":
        original = frozen_copy / LOCK_ARCHIVE
        original.write_bytes(original.read_bytes() + b" ")
    else:
        path = frozen_copy / LOCK_EXTENSION
        document = json.loads(path.read_text())
        document["scope"] = "all_dependencies"
        path.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "reference", [WORKER_READ_CODEC_LOCK_ARCHIVE, WORKER_READ_CODEC_LOCK_EXTENSION]
)
@pytest.mark.parametrize("change", ["missing", "symlink"])
def test_new_archive_and_receipt_cannot_be_missing_or_redirected(
    frozen_copy: Path, reference: Path, change: str
) -> None:
    path = frozen_copy / reference
    if change == "missing":
        path.unlink()
    else:
        target = path.with_suffix(".redirected")
        path.rename(target)
        path.symlink_to(target)
    assert verify(frozen_copy)
