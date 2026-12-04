from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from scripts.verify_m3_s0_design_freeze import (
    AGENT_LOCK_ARCHIVE,
    AGENT_LOCK_EXTENSION,
    COGNITIVE_LOCK_ARCHIVE,
    COGNITIVE_LOCK_EXTENSION,
    DELIVERY_LOCK_ARCHIVE,
    DELIVERY_LOCK_EXTENSION,
    DISPATCHER_STORE_LOCK_ARCHIVE,
    DISPATCHER_STORE_LOCK_EXTENSION,
    ENV_EXAMPLE_ARCHIVE,
    ENV_EXAMPLE_EXTENSION,
    LOCK_ARCHIVE,
    LOCK_EXTENSION,
    MANIFEST,
    MODEL_LOCK_ARCHIVE,
    MODEL_LOCK_EXTENSION,
    READER_LOCK_ARCHIVE,
    READER_LOCK_EXTENSION,
    ROOT,
    TRANSPORT_LOCK_ARCHIVE,
    TRANSPORT_LOCK_EXTENSION,
    WORKER_LOCK_ARCHIVE,
    WORKER_LOCK_EXTENSION,
    WORKER_READ_CODEC_LOCK_ARCHIVE,
    WORKER_READ_CODEC_LOCK_EXTENSION,
    verify,
)


@pytest.fixture
def frozen_copy(tmp_path: Path) -> Path:
    document = json.loads((ROOT / MANIFEST).read_text())
    for entry in document["files"]:
        path = Path(entry["path"])
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    (tmp_path / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / MANIFEST, tmp_path / MANIFEST)
    for path in (
        LOCK_ARCHIVE,
        LOCK_EXTENSION,
        MODEL_LOCK_ARCHIVE,
        MODEL_LOCK_EXTENSION,
        TRANSPORT_LOCK_ARCHIVE,
        TRANSPORT_LOCK_EXTENSION,
        AGENT_LOCK_ARCHIVE,
        AGENT_LOCK_EXTENSION,
        WORKER_LOCK_ARCHIVE,
        WORKER_LOCK_EXTENSION,
        COGNITIVE_LOCK_ARCHIVE,
        COGNITIVE_LOCK_EXTENSION,
        DELIVERY_LOCK_ARCHIVE,
        DELIVERY_LOCK_EXTENSION,
        READER_LOCK_ARCHIVE,
        READER_LOCK_EXTENSION,
        WORKER_READ_CODEC_LOCK_ARCHIVE,
        WORKER_READ_CODEC_LOCK_EXTENSION,
        DISPATCHER_STORE_LOCK_ARCHIVE,
        DISPATCHER_STORE_LOCK_EXTENSION,
        ENV_EXAMPLE_ARCHIVE,
        ENV_EXAMPLE_EXTENSION,
    ):
        if (ROOT / path).is_file():
            shutil.copyfile(ROOT / path, tmp_path / path)
    return tmp_path


def test_real_frozen_sources_match() -> None:
    assert verify(ROOT) == []


def test_freeze_cache_cannot_survive_a_later_receipt_change(frozen_copy: Path) -> None:
    assert verify(frozen_copy) == []
    receipt = frozen_copy / DISPATCHER_STORE_LOCK_EXTENSION
    original = receipt.read_bytes()
    receipt.write_bytes(original + b"invalid")
    assert verify(frozen_copy)
    receipt.write_bytes(original)
    assert verify(frozen_copy) == []


def test_freeze_cache_rejects_input_change_during_verification(
    frozen_copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import verify_m3_s0_design_freeze as module

    original = module._verify_files

    def mutate_after_checks(root: Path) -> list[str]:
        result = original(root)
        assert result == []
        receipt = root / ENV_EXAMPLE_EXTENSION
        receipt.write_bytes(receipt.read_bytes() + b" ")
        return result

    monkeypatch.setattr(module, "_verify_files", mutate_after_checks)
    assert verify(frozen_copy) == ["design freeze inputs changed during verification"]


@pytest.mark.parametrize("change", ["external", "extra_edge", "removed_edge", "receipt", "base"])
def test_dispatcher_store_extension_cannot_adopt_other_changes(
    frozen_copy: Path, change: str
) -> None:
    import hashlib
    import re

    lock = frozen_copy / "uv.lock"
    content = lock.read_text()
    receipt = frozen_copy / DISPATCHER_STORE_LOCK_EXTENSION
    document = json.loads(receipt.read_text())
    if change == "external":
        updated = content.replace('version = "0.28.1"', 'version = "0.28.2"', 1)
        assert updated != content
        content = updated
    elif change in {"extra_edge", "removed_edge"}:
        block = re.search(r'name = "gridcrew-dispatcher".*?(?=\n\[\[package\]\])', content, re.S)
        assert block is not None
        updated = block.group()
        if change == "extra_edge":
            updated = updated.replace(
                "dependencies = [", 'dependencies = [\n    { name = "unapproved" },', 1
            )
        else:
            updated = updated.replace('    { name = "gridcrew-object-store" },\n', "", 1)
        assert updated != block.group()
        content = content[: block.start()] + updated + content[block.end() :]
    elif change == "receipt":
        document["allow_other_changes"] = True
    else:
        base = frozen_copy / DISPATCHER_STORE_LOCK_ARCHIVE
        base.write_bytes(base.read_bytes() + b" ")
    lock.write_text(content)
    document.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=hashlib.sha256(lock.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize("change", ["active_value", "comment", "receipt", "base"])
def test_openai_example_comments_preserve_all_active_defaults(
    frozen_copy: Path, change: str
) -> None:
    import hashlib

    example = frozen_copy / ".env.m3.example"
    content = example.read_text()
    receipt = frozen_copy / ENV_EXAMPLE_EXTENSION
    document = json.loads(receipt.read_text())
    if change == "active_value":
        updated = content.replace("=false", "=true", 1)
        assert updated != content
        content = updated
    elif change == "comment":
        content += "# unrecorded comment\n"
    elif change == "receipt":
        document["allow_other_changes"] = True
    else:
        base = frozen_copy / ENV_EXAMPLE_ARCHIVE
        base.write_bytes(base.read_bytes() + b" ")
    example.write_text(content)
    document.update(
        implementation_bytes=len(example.read_bytes()),
        implementation_sha256=hashlib.sha256(example.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "change", ["external_pin", "extra_edge", "removed_edge", "source", "receipt", "base"]
)
def test_evaluation_reader_extension_accepts_only_the_recorded_existing_api_edge(
    frozen_copy: Path,
    change: str,
) -> None:
    from hashlib import sha256

    lock = frozen_copy / "uv.lock"
    content = lock.read_text()
    receipt = frozen_copy / READER_LOCK_EXTENSION
    document = json.loads(receipt.read_text())
    marker = 'source = { editable = "apps/api" }'
    start = content.index(marker)
    head, tail = content[:start], content[start:]
    if change == "external_pin":
        content = content.replace('version = "0.28.1"', 'version = "0.28.2"', 1)
        assert content != lock.read_text()
    elif change == "extra_edge":
        content = head + tail.replace(
            "dependencies = [", 'dependencies = [\n    { name = "unapproved" },', 1
        )
    elif change == "removed_edge":
        content = head + tail.replace('    { name = "gridcrew-model-gateway" },\n', "", 1)
    elif change == "source":
        content = content.replace(
            'name = "gridcrew-model-gateway", editable = "packages/py/model_gateway"',
            'name = "gridcrew-model-gateway", editable = "packages/py/unapproved"',
            1,
        )
    elif change == "receipt":
        document["allow_other_changes"] = True
    else:
        path = frozen_copy / READER_LOCK_ARCHIVE
        path.write_bytes(path.read_bytes() + b" ")
    lock.write_text(content)
    document.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=sha256(lock.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize("change", ["pin", "extra_edge", "removed_edge", "receipt", "base"])
def test_delivery_worker_extension_admits_only_three_existing_internal_edges(
    frozen_copy: Path,
    change: str,
) -> None:
    from hashlib import sha256

    lock = frozen_copy / "uv.lock"
    content = lock.read_text()
    receipt = frozen_copy / DELIVERY_LOCK_EXTENSION
    doc = json.loads(receipt.read_text())
    start = content.index('source = { editable = "workers/artifact" }')
    head, tail = content[:start], content[start:]
    if change == "pin":
        tail = tail.replace('specifier = "==1.30.0"', 'specifier = ">=1.30.0"', 1)
    elif change == "extra_edge":
        tail = tail.replace("dependencies = [", 'dependencies = [\n    { name = "unapproved" },', 1)
    elif change == "removed_edge":
        tail = tail.replace('    { name = "gridcrew-application" },\n', "", 1)
    elif change == "receipt":
        doc["allow_other_changes"] = True
    else:
        base = frozen_copy / DELIVERY_LOCK_ARCHIVE
        base.write_bytes(base.read_bytes() + b" ")
    lock.write_text(head + tail)
    doc.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=sha256(lock.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(doc))
    assert verify(frozen_copy)


@pytest.mark.parametrize("change", ["constraint", "extra_edge", "removed_edge", "receipt", "base"])
def test_cognitive_composition_extension_preserves_all_unapproved_fields(
    frozen_copy: Path, change: str
) -> None:
    from hashlib import sha256

    lock = frozen_copy / "uv.lock"
    content = lock.read_text()
    receipt = frozen_copy / COGNITIVE_LOCK_EXTENSION
    document = json.loads(receipt.read_text())
    marker = 'source = { editable = "workers/agent" }'
    start = content.index(marker)
    head, tail = content[:start], content[start:]
    if change == "constraint":
        tail = tail.replace('specifier = ">=2.0,<2.1"', 'specifier = ">=2.0"', 1)
    elif change == "extra_edge":
        tail = tail.replace("dependencies = [", 'dependencies = [\n    { name = "unapproved" },', 1)
    elif change == "removed_edge":
        tail = tail.replace('    { name = "gridcrew-model-gateway" },\n', "", 1)
    elif change == "receipt":
        document["allow_other_changes"] = True
    else:
        path = frozen_copy / COGNITIVE_LOCK_ARCHIVE
        path.write_bytes(path.read_bytes() + b" ")
    lock.write_text(head + tail)
    document.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=sha256(lock.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize("change", ["external_pin", "extra_edge", "removed_edge", "receipt"])
def test_worker_composition_extension_cannot_admit_any_other_delta(
    frozen_copy: Path, change: str
) -> None:
    from hashlib import sha256

    lock = frozen_copy / "uv.lock"
    content = lock.read_text()
    receipt = frozen_copy / WORKER_LOCK_EXTENSION
    document = json.loads(receipt.read_text())
    if change == "external_pin":
        content = content.replace('specifier = "==1.30.0"', 'specifier = ">=1.30.0"', 1)
    elif change == "extra_edge":
        marker = 'source = { editable = "workers/dispatcher" }\ndependencies = ['
        content = content.replace(marker, marker + '\n    { name = "gridcrew-model-gateway" },', 1)
    elif change == "removed_edge":
        marker = 'source = { editable = "workers/tool" }\ndependencies = ['
        start = content.index(marker)
        head, tail = content[:start], content[start:]
        content = head + tail.replace('    { name = "gridcrew-object-store" },\n', "", 1)
    else:
        document["allow_other_changes"] = True
    lock.write_text(content)
    document.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=sha256(lock.read_bytes()).hexdigest(),
    )
    receipt.write_text(json.dumps(document))
    assert verify(frozen_copy)


@pytest.mark.parametrize(
    "change", ["runtime_source", "runtime_dependency", "runtime_pin", "receipt_extra"]
)
def test_agent_runtime_extension_remains_an_exact_first_party_delta(
    frozen_copy: Path, change: str
) -> None:
    from hashlib import sha256

    lock = frozen_copy / "uv.lock"
    text = lock.read_text()
    receipt_path = frozen_copy / AGENT_LOCK_EXTENSION
    document = json.loads(receipt_path.read_text())
    if change == "runtime_source":
        text = text.replace(
            'source = { editable = "packages/py/agent_runtime" }',
            'source = { registry = "https://unapproved.invalid/simple" }',
            1,
        )
    elif change == "runtime_dependency":
        marker = 'source = { editable = "packages/py/agent_runtime" }\ndependencies = ['
        text = text.replace(marker, marker + '\n    { name = "unapproved-sdk" },', 1)
    elif change == "runtime_pin":
        text = text.replace('specifier = "==1.6.6"', 'specifier = ">=1.6.6"', 1)
    else:
        document["allow_other_changes"] = True
    lock.write_text(text)
    document.update(
        implementation_bytes=len(lock.read_bytes()),
        implementation_sha256=sha256(lock.read_bytes()).hexdigest(),
    )
    receipt_path.write_text(json.dumps(document))
    assert verify(frozen_copy)


def test_frozen_copy_is_valid_before_negative_mutation(frozen_copy: Path) -> None:
    assert verify(frozen_copy) == []


@pytest.mark.parametrize(
    "alteration",
    [
        "external_version",
        "external_hash",
        "unplanned_internal",
        "remote_gateway",
        "extra_application_edge",
        "header",
        "header_bool",
        "header_float",
        "receipt_bool",
        "base_archive",
        "receipt",
        "frontend_lock",
        "httpx_direct_pin",
    ],
)
def test_internal_extension_cannot_change_external_or_unplanned_graph(
    frozen_copy: Path,
    alteration: str,
) -> None:
    lock = frozen_copy / "uv.lock"
    active_receipt = AGENT_LOCK_EXTENSION
    text = lock.read_text()
    if alteration == "external_version":
        text = text.replace('version = "1.20.0"', 'version = "1.20.1"', 1)
    elif alteration == "external_hash":
        offset = text.index('hash = "sha256:') + len('hash = "sha256:')
        text = text[:offset] + ("1" if text[offset] == "0" else "0") + text[offset + 1 :]
    elif alteration == "unplanned_internal":
        text = text.replace("gridcrew-tool-gateway", "gridcrew-unplanned-gateway")
    elif alteration == "remote_gateway":
        text = text.replace(
            'source = { editable = "packages/py/tool_gateway" }',
            'source = { registry = "https://pypi.org/simple" }',
        )
    elif alteration == "extra_application_edge":
        text = text.replace(
            '{ name = "gridcrew-tool-gateway" },',
            '{ name = "gridcrew-tool-gateway" },\n    { name = "unexpected" },',
            1,
        )
    elif alteration == "header":
        text = text.replace("revision = 3", "revision = 4", 1)
    elif alteration == "header_bool":
        text = text.replace("version = 1\n", "version = true\n", 1)
    elif alteration == "header_float":
        text = text.replace("version = 1\n", "version = 1.0\n", 1)
    elif alteration == "base_archive":
        p = frozen_copy / LOCK_ARCHIVE
        p.write_bytes(p.read_bytes() + b" ")
    elif alteration == "receipt":
        p = frozen_copy / active_receipt
        body = json.loads(p.read_text())
        body["scope"] = "all_first_party"
        p.write_text(json.dumps(body))
    elif alteration == "receipt_bool":
        p = frozen_copy / active_receipt
        body = json.loads(p.read_text())
        body["schema_version"] = True
        p.write_text(json.dumps(body))
    elif alteration == "httpx_direct_pin":
        text = text.replace('specifier = "==0.28.1"', 'specifier = ">=0.28.1"', 1)
    else:
        p = frozen_copy / "pnpm-lock.yaml"
        p.write_bytes(p.read_bytes() + b" ")
    if text != lock.read_text():
        lock.write_text(text)
        # Updating the claimed current SHA must not turn a forbidden delta into an admission.
        from hashlib import sha256

        p = frozen_copy / active_receipt
        body = json.loads(p.read_text())
        body["implementation_bytes"] = len(lock.read_bytes())
        body["implementation_sha256"] = sha256(lock.read_bytes()).hexdigest()
        p.write_text(json.dumps(body))
    assert verify(frozen_copy)


@pytest.mark.parametrize("path", [LOCK_EXTENSION, MODEL_LOCK_ARCHIVE, TRANSPORT_LOCK_ARCHIVE])
def test_model_extension_cannot_break_its_approved_tool_chain(
    frozen_copy: Path, path: Path
) -> None:
    if path == LOCK_EXTENSION:
        document = json.loads((frozen_copy / path).read_text())
        document["scope"] = "unrestricted"
        (frozen_copy / path).write_text(json.dumps(document))
    else:
        (frozen_copy / path).write_bytes((frozen_copy / path).read_bytes() + b" ")
    assert verify(frozen_copy)


def test_source_tampering_is_detected(frozen_copy: Path) -> None:
    path = frozen_copy / "tests/fixtures/m3_parallel/candidate_expectations.json"
    path.write_bytes(path.read_bytes() + b" ")
    assert any("frozen source changed" in error for error in verify(frozen_copy))


@pytest.mark.parametrize("alteration", ["private_path", "budget", "fake_live", "duplicate"])
def test_unsafe_or_false_freeze_record_is_rejected(frozen_copy: Path, alteration: str) -> None:
    path = frozen_copy / MANIFEST
    document = json.loads(path.read_text())
    if alteration == "private_path":
        document["files"][0]["path"] = ".env.m3"
    elif alteration == "budget":
        document["safe_configuration"]["budgets"]["total"] = "501"
    elif alteration == "fake_live":
        document["safe_configuration"]["live_model_verified"] = True
    else:
        document["files"][0] = document["files"][1]
    path.write_text(json.dumps(document))
    assert verify(frozen_copy)
