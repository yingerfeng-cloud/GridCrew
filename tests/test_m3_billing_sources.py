"""Synthetic native-schema examples and real filesystem checks, never real account bills."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.model_charges import ModelChargeStatement
from gridcrew_model_gateway.billing_sources import (
    BillingSourceScope,
    billing_source_summary,
    decode_billing_page,
)

from scripts.import_m3_billing_source import MANIFEST_PROFILE, ROOT, import_source
from scripts.m3_database_support import controlled_environment


def scope(provider: str = "bailian") -> BillingSourceScope:
    return BillingSourceScope(cast(Any, provider), "123450001", "synthetic-product", "2026-10")


def response(provider: str = "bailian") -> dict[str, Any]:
    if provider == "bailian":
        return {
            "Success": True,
            "Code": "Success",
            "RequestId": "synthetic-billing-query-not-inference",
            "Data": {
                "AccountID": "123450001",
                "BillingCycle": "2026-10",
                "TotalCount": 1,
                "MaxResults": 300,
                "NextToken": "",
                "Items": [
                    {
                        "BillAccountID": "123450001",
                        "OwnerID": "123450001",
                        "ProductCode": "synthetic-product",
                        "Currency": "CNY",
                        "BillingDate": "2026-10-21",
                        "PretaxAmount": "0.123456789012345678",
                    }
                ],
            },
        }
    return {
        "ResponseMetadata": {
            "Action": "ListBillDetail",
            "Version": "2022-01-01",
            "RequestId": "synthetic-billing-query-not-inference",
        },
        "Result": {
            "Offset": 0,
            "Limit": 300,
            "Total": 1,
            "List": [
                {
                    "BillDetailId": "synthetic-row-1",
                    "PayerID": "123450001",
                    "OwnerID": "123450001",
                    "Product": "synthetic-product",
                    "Currency": "CNY",
                    "BillPeriod": "2026-10",
                    "PayableAmount": "0.123456789012345678",
                }
            ],
        },
    }


def encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode()


@pytest.mark.parametrize("provider", ["bailian", "ark"])
def test_native_source_keeps_precision_and_does_not_confirm_charges(provider: str) -> None:
    raw = encode(response(provider)).replace(b'"0.123456789012345678"', b"0.123456789012345678")
    page = decode_billing_page(raw, scope(provider))
    result = billing_source_summary((page,))
    assert result["reported_amount_cny"] == "0.123456789012345678"
    assert result["actual_task_cost_status"] == "unknown"
    assert all(
        result[key] is False
        for key in (
            "scope_authorization_verified",
            "inference_request_attribution_verified",
            "supplier_authenticity_verified",
            "account_bill_finality_verified",
            "charge_Evidence_created",
            "budget_reservations_released",
        )
    )
    assert page.body_checksum == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        ModelChargeStatement.model_validate(result)
    assert "123450001" not in json.dumps(result) and "123450001" not in repr(page)
    assert (
        page.query_request_id_checksum
        == hashlib.sha256(b"synthetic-billing-query-not-inference").hexdigest()
    )


@pytest.mark.parametrize("amount", ["-0.01000000", "0", "2.123456789012345678"])
def test_refunds_and_zero_remain_reported_source_amounts(amount: str) -> None:
    value = response()
    value["Data"]["Items"][0]["PretaxAmount"] = amount
    result = billing_source_summary((decode_billing_page(encode(value), scope()),))
    assert result["reported_amount_cny"] == amount
    assert result["actual_task_cost_status"] == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        "payer",
        "owner",
        "product",
        "currency",
        "cycle",
        "error",
        "duplicate",
        "missing_amount",
        "nan",
        "bool_amount",
        "overscale",
        "invalid_date",
        "month",
        "total",
        "limit",
        "next_cursor",
    ],
)
@pytest.mark.parametrize("provider", ["bailian", "ark"])
def test_foreign_ambiguous_or_malformed_source_is_rejected_without_payload_echo(
    provider: str, change: str
) -> None:
    value = response(provider)
    data = value["Data"] if provider == "bailian" else value["Result"]
    rows = data["Items"] if provider == "bailian" else data["List"]
    row = rows[0]
    amount = "PretaxAmount" if provider == "bailian" else "PayableAmount"
    if change in {"payer", "owner", "product", "currency"}:
        key = {
            "payer": "BillAccountID" if provider == "bailian" else "PayerID",
            "owner": "OwnerID",
            "product": "ProductCode" if provider == "bailian" else "Product",
            "currency": "Currency",
        }[change]
        row[key] = "rejected-private-value"
    elif change == "cycle":
        (data if provider == "bailian" else row)[
            "BillingCycle" if provider == "bailian" else "BillPeriod"
        ] = "2026-09"
    elif change == "error":
        if provider == "bailian":
            value["Success"] = False
        else:
            value["ResponseMetadata"]["Error"] = {}
    elif change == "duplicate":
        rows.append(copy.deepcopy(row))
        data["TotalCount" if provider == "bailian" else "Total"] = 2
    elif change == "missing_amount":
        del row[amount]
    elif change == "nan":
        row[amount] = "NaN"
    elif change == "bool_amount":
        row[amount] = True
    elif change == "overscale":
        row[amount] = "0.0000000000000000001"
    elif change == "invalid_date":
        if provider == "bailian":
            row["BillingDate"] = "2026-10-00"
        else:
            value["ResponseMetadata"]["Version"] = "unreviewed-version"
    elif change == "month":
        if provider == "bailian":
            row["BillingDate"] = "2026-09-30"
        else:
            data["Warning"] = "partial results"
    elif change == "total":
        data["TotalCount" if provider == "bailian" else "Total"] = True
    elif change == "limit":
        data["MaxResults" if provider == "bailian" else "Limit"] = 301
    else:
        if provider == "bailian":
            data["NextToken"] = "\x00"
        else:
            data["Offset"] = 1
    with pytest.raises(ValueError) as error:
        decode_billing_page(encode(value), scope(provider))
    assert "rejected-private-value" not in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"Success":true,"Success":true}',
        b"[]",
        b'{"number":NaN}',
        b"\xff",
        b"{" * 25,
        b" " * 1048577,
    ],
)
def test_unbounded_duplicate_or_invalid_json_has_fixed_errors(raw: bytes) -> None:
    with pytest.raises(ValueError):
        decode_billing_page(raw, scope())


@pytest.mark.parametrize("provider", ["bailian", "ark"])
def test_complete_pages_and_dropped_reordered_or_duplicate_pages(provider: str) -> None:
    first, second = response(provider), response(provider)
    if provider == "bailian":
        for page in (first, second):
            page["Data"]["TotalCount"] = 2
        first["Data"]["NextToken"] = "synthetic-next-page"
        second["Data"]["Items"][0]["InstanceID"] = "synthetic-instance-2"
        cursor = "synthetic-next-page"
    else:
        for page in (first, second):
            page["Result"]["Total"] = 2
        second["Result"]["Offset"] = 1
        second["Result"]["List"][0]["BillDetailId"] = "synthetic-row-2"
        cursor = "1"
    a = decode_billing_page(encode(first), scope(provider))
    b = decode_billing_page(encode(second), scope(provider), request_cursor=cursor)
    assert billing_source_summary((a, b))["reported_amount_cny"] == "0.246913578024691356"
    for pages in ((a,), (b, a), (a, a), (a, b, b)):
        with pytest.raises(ValueError):
            billing_source_summary(pages)


def write(path: Path, value: object) -> None:
    path.write_bytes(encode(value))
    path.chmod(0o600)


def manifest(tmp_path: Path) -> Path:
    value = {
        "profile": MANIFEST_PROFILE,
        "provider": "bailian",
        "account_id": "123450001",
        "product_code": "synthetic-product",
        "billing_cycle": "2026-10",
        **{key: str(uuid4()) for key in ("tenant_id", "organization_id", "workspace_id")},
        "pages": [{"file": "page.json", "request_cursor": ""}],
    }
    path = tmp_path / "manifest.json"
    write(path, value)
    write(tmp_path / "page.json", response())
    (tmp_path / ".tools").mkdir()
    return path


def test_import_archives_exact_native_bytes_and_private_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = manifest(tmp_path)
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", "never-read-provider-config")
    output = tmp_path / ".tools" / "archive"
    result = import_source(path, output, root=tmp_path)
    assert (output / "manifest.bin").read_bytes() == path.read_bytes()
    assert (output / "page-0001.bin").read_bytes() == (tmp_path / "page.json").read_bytes()
    summary = json.loads(result.read_text())
    assert summary["network_requests"] == summary["model_generation_requests"] == 0
    assert (
        summary["actual_task_cost_status"] == "unknown"
        and summary["supplier_authenticity_verified"] is False
    )
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in output.iterdir())
    with pytest.raises(FileExistsError):
        import_source(path, output, root=tmp_path)
    assert (
        json.loads((output / "complete.json").read_text())["status"]
        == "source_archived_billing_unverified"
    )


@pytest.mark.parametrize(
    "change",
    [
        "symlink",
        "hardlink",
        "readable",
        "traversal",
        "output_traversal",
        "public_output",
        "missing_page",
        "bad_scope",
        "unknown_manifest_field",
        "env_file",
        "fifo",
    ],
)
def test_private_import_rejects_unsafe_paths_files_and_scope(tmp_path: Path, change: str) -> None:
    path = manifest(tmp_path)
    page = tmp_path / "page.json"
    output = tmp_path / ".tools" / "archive"
    if change == "symlink":
        page.rename(tmp_path / "source.json")
        page.symlink_to(tmp_path / "source.json")
    elif change == "hardlink":
        os.link(page, tmp_path / "linked.json")
    elif change == "readable":
        page.chmod(0o644)
    elif change == "traversal":
        doc = json.loads(path.read_text())
        doc["pages"][0]["file"] = "../page.json"
        write(path, doc)
    elif change == "output_traversal":
        output = tmp_path / ".tools" / ".." / "public-archive"
    elif change == "public_output":
        output = tmp_path / "public-archive"
    elif change == "missing_page":
        page.unlink()
    elif change == "bad_scope":
        doc = json.loads(path.read_text())
        doc["tenant_id"] = "00000000-0000-0000-0000-000000000000"
        write(path, doc)
    elif change == "unknown_manifest_field":
        doc = json.loads(path.read_text())
        doc["confirm_charges"] = True
        write(path, doc)
    elif change == "fifo":
        page.unlink()
        os.mkfifo(page, 0o600)
    else:
        path = tmp_path / ".env.m3"
        path.write_text("do-not-open")
        path.chmod(0o600)
    with pytest.raises((ValueError, OSError)):
        import_source(path, output, root=tmp_path)
    assert not (output / "complete.json").exists()


def test_real_cli_archives_source_without_echoing_private_billing_data(tmp_path: Path) -> None:
    path = manifest(tmp_path)
    with tempfile.TemporaryDirectory(prefix="billing-cli-", dir=ROOT / ".tools") as temporary:
        output = Path(temporary) / "archive"
        process = subprocess.run(  # noqa: S603 -- fixed module, pytest paths, no shell
            [
                sys.executable,
                "-m",
                "scripts.import_m3_billing_source",
                "--manifest",
                str(path),
                "--output-dir",
                str(output),
            ],
            cwd=ROOT,
            env=controlled_environment(os.environ),
            capture_output=True,
            timeout=15,
            check=False,
        )
        assert process.returncode == 0, process.stderr.decode()
        result = json.loads(process.stdout)
        assert result["billing_verified"] is False
        assert result["model_generation_requests"] == 0
        assert result["summary_path"] == str(output / "summary.json")
        assert all(
            private not in process.stdout + process.stderr
            for private in (
                b"123450001",
                b"0.123456789012345678",
                b"synthetic-billing-query-not-inference",
            )
        )
        assert (output / "page-0001.bin").read_bytes() == (tmp_path / "page.json").read_bytes()
        assert (output / "complete.json").is_file()
        assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in output.iterdir())


@pytest.mark.parametrize("failed_file", ["summary.json", "complete.pending"])
def test_partial_write_preserves_originals_without_complete_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_file: str
) -> None:
    from scripts import import_m3_billing_source as module

    path = manifest(tmp_path)
    original = (tmp_path / "page.json").read_bytes()
    output = tmp_path / ".tools" / "archive"
    real_write = module._write

    def fail_summary(directory: int, name: str, raw: bytes) -> None:
        if name == failed_file:
            raise OSError("synthetic disk failure")
        real_write(directory, name, raw)

    monkeypatch.setattr(module, "_write", fail_summary)
    with pytest.raises(OSError, match="synthetic disk failure"):
        import_source(path, output, root=tmp_path)
    assert (tmp_path / "page.json").read_bytes() == original
    assert (output / "page-0001.bin").read_bytes() == original
    assert not (output / "complete.json").exists()
    with pytest.raises(FileExistsError):
        import_source(path, output, root=tmp_path)
