"""Decode native billing pages without turning aggregate or uploaded data into a charge.

Aliyun DescribeInstanceBill and Volcengine ListBillDetail are account/instance billing
sources. Their query RequestId is not an inference request ID. No network, credentials,
ledger settlement or confirmed ModelChargeStatement is produced here.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Literal

from gridcrew_contracts.json_values import decode_json

Provider = Literal["bailian", "ark"]
MAX_PAGE_BYTES = 1048576
MAX_PAGES = 64


@dataclass(frozen=True, slots=True, repr=False)
class BillingSourceScope:
    provider: Provider
    account_id: str
    product_code: str
    billing_cycle: str

    def __post_init__(self) -> None:
        if (
            not all(
                isinstance(value, str)
                for value in (self.provider, self.account_id, self.product_code, self.billing_cycle)
            )
            or self.provider not in {"bailian", "ark"}
            or not re.fullmatch(r"[0-9]{1,32}", self.account_id)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", self.product_code)
            or not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", self.billing_cycle)
        ):
            raise ValueError("billing.invalid_source_scope")


@dataclass(frozen=True, slots=True, repr=False)
class BillingSourceRow:
    row_key: str
    source_row_checksum: str
    reported_amount_cny: Decimal
    amount_field: Literal["PretaxAmount", "PayableAmount"]


@dataclass(frozen=True, slots=True, repr=False)
class BillingSourcePage:
    scope: BillingSourceScope
    body_checksum: str
    body_bytes: int
    query_request_id_checksum: str
    rows: tuple[BillingSourceRow, ...]
    total_count: int
    request_cursor: str
    next_cursor: str


def _text(value: Any, *, maximum: int = 256) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.isprintable():
        raise ValueError("billing.invalid_text_field")
    return value


def _integer(value: Any, maximum: int = 2147483647) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("billing.invalid_pagination")
    return value


def _amount(value: Any) -> Decimal:
    # json.loads(parse_float=Decimal) preserves the supplier's decimal digits.
    if type(value) not in {int, Decimal, str}:
        raise ValueError("billing.invalid_amount")
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ValueError("billing.invalid_amount") from None
    parts = amount.as_tuple()
    if (
        not amount.is_finite()
        or not isinstance(parts.exponent, int)
        or abs(parts.exponent) > 18
        or len(parts.digits) + max(parts.exponent, 0) > 38
    ):
        raise ValueError("billing.invalid_amount")
    return amount


def _canonical(value: Any) -> str:
    # Decimal JSON numbers retain their exact value for duplicate-page detection.
    # Their type is tagged to distinguish a number from an identically spelled string.
    if isinstance(value, Decimal):
        return "decimal:" + str(value)
    if isinstance(value, dict):
        return "object:" + json.dumps(
            {key: _canonical(item) for key, item in sorted(value.items())}, ensure_ascii=True
        )
    if isinstance(value, list):
        return "array:" + json.dumps([_canonical(item) for item in value], ensure_ascii=True)
    return "scalar:" + json.dumps(value, ensure_ascii=True, allow_nan=False)


def _checksum(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def decode_billing_page(
    body: bytes, scope: BillingSourceScope, *, request_cursor: str = ""
) -> BillingSourcePage:
    """Read only the exact declared account/product/month; never silently discard rows."""
    try:
        decode_json(body, max_bytes=MAX_PAGE_BYTES, max_depth=12, max_nodes=32768)
        value = json.loads(body, parse_float=Decimal)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("billing.invalid_json") from None
    if not isinstance(value, dict):
        raise ValueError("billing.invalid_envelope")
    if (
        not isinstance(request_cursor, str)
        or len(request_cursor) > 2048
        or (request_cursor and not request_cursor.isprintable())
    ):
        raise ValueError("billing.invalid_pagination")
    if scope.provider == "bailian":
        if value.get("Success") is not True or value.get("Code") != "Success":
            raise ValueError("billing.unsuccessful_query")
        data = value.get("Data")
        if not isinstance(data, dict):
            raise ValueError("billing.invalid_envelope")
        if (data.get("AccountID"), data.get("BillingCycle")) != (
            scope.account_id,
            scope.billing_cycle,
        ):
            raise ValueError("billing.account_or_cycle_mismatch")
        rows = data.get("Items")
        next_cursor = data.get("NextToken", "")
        if (
            not isinstance(next_cursor, str)
            or len(next_cursor) > 2048
            or (next_cursor and not next_cursor.isprintable())
        ):
            raise ValueError("billing.invalid_pagination")
        total = _integer(data.get("TotalCount"))
        limit = _integer(data.get("MaxResults"), 300)
        query_id = _text(value.get("RequestId"))
        amount_field: Literal["PretaxAmount", "PayableAmount"] = "PretaxAmount"
    else:
        metadata, data = value.get("ResponseMetadata"), value.get("Result")
        if not isinstance(metadata, dict) or not isinstance(data, dict):
            raise ValueError("billing.invalid_envelope")
        if metadata.get("Error") is not None or metadata.get("Action") != "ListBillDetail":
            raise ValueError("billing.unsuccessful_query")
        if metadata.get("Version") != "2022-01-01" or data.get("Warning"):
            raise ValueError("billing.unsupported_or_partial_query")
        query_id = _text(metadata.get("RequestId"))
        rows = data.get("List")
        total = _integer(data.get("Total"))
        limit = _integer(data.get("Limit"), 300)
        offset = _integer(data.get("Offset"))
        if request_cursor != (str(offset) if offset else ""):
            raise ValueError("billing.invalid_pagination")
        next_cursor = (
            str(offset + len(rows)) if isinstance(rows, list) and offset + len(rows) < total else ""
        )
        amount_field = "PayableAmount"
    if (
        not isinstance(rows, list)
        or not 1 <= limit <= 300
        or len(rows) > limit
        or len(rows) > total
    ):
        raise ValueError("billing.invalid_pagination")
    if next_cursor and (not rows or next_cursor == request_cursor):
        raise ValueError("billing.invalid_pagination")
    observations = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("billing.invalid_row")
        expected: tuple[str, ...]
        if scope.provider == "bailian":
            expected = (scope.account_id, scope.account_id, scope.product_code, "CNY")
            actual = tuple(
                row.get(k) for k in ("BillAccountID", "OwnerID", "ProductCode", "Currency")
            )
            native_key = _checksum(row)
            billing_date = row.get("BillingDate", "")
            if billing_date:
                try:
                    if (
                        not isinstance(billing_date, str)
                        or date.fromisoformat(billing_date).isoformat() != billing_date
                        or billing_date[:7] != scope.billing_cycle
                    ):
                        raise ValueError("billing.account_or_cycle_mismatch")
                except ValueError:
                    raise ValueError("billing.account_or_cycle_mismatch") from None
        else:
            expected = (
                scope.account_id,
                scope.account_id,
                scope.product_code,
                "CNY",
                scope.billing_cycle,
            )
            actual = tuple(
                row.get(k) for k in ("PayerID", "OwnerID", "Product", "Currency", "BillPeriod")
            )
            native_key = _text(row.get("BillDetailId"))
        if actual != expected:
            raise ValueError("billing.account_product_or_currency_mismatch")
        observations.append(
            BillingSourceRow(
                row_key=_checksum(
                    [scope.provider, scope.account_id, scope.billing_cycle, native_key]
                ),
                source_row_checksum=_checksum(row),
                reported_amount_cny=_amount(row.get(amount_field)),
                amount_field=amount_field,
            )
        )
    if len({r.row_key for r in observations}) != len(observations):
        raise ValueError("billing.duplicate_rows")
    return BillingSourcePage(
        scope,
        hashlib.sha256(body).hexdigest(),
        len(body),
        hashlib.sha256(query_id.encode()).hexdigest(),
        tuple(observations),
        total,
        request_cursor,
        next_cursor,
    )


def billing_source_summary(pages: tuple[BillingSourcePage, ...]) -> dict[str, object]:
    """Validate complete pagination; the resulting sum is still an unverified upload."""
    if not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError("billing.page_count_limit")
    first = pages[0]
    cursor = ""
    rows: list[BillingSourceRow] = []
    bodies, cursors = set(), set()
    for index, page in enumerate(pages):
        if (
            page.scope != first.scope
            or page.total_count != first.total_count
            or page.request_cursor != cursor
            or page.body_checksum in bodies
            or (index and not cursor)
            or page.request_cursor in cursors
        ):
            raise ValueError("billing.incomplete_or_conflicting_pages")
        rows.extend(page.rows)
        bodies.add(page.body_checksum)
        cursors.add(page.request_cursor)
        cursor = page.next_cursor
    if cursor or len(rows) != first.total_count or len({r.row_key for r in rows}) != len(rows):
        raise ValueError("billing.incomplete_or_duplicate_rows")
    with localcontext() as precision:
        precision.prec = 80
        reported = sum((row.reported_amount_cny for row in rows), start=Decimal("0"))
    return {
        "profile": "gridcrew.model.uploaded-billing-source.v1",
        "provider": first.scope.provider,
        "source_scope_checksum": _checksum(
            [
                first.scope.provider,
                first.scope.account_id,
                first.scope.product_code,
                first.scope.billing_cycle,
            ]
        ),
        "billing_cycle": first.scope.billing_cycle,
        "status": "unverified_uploaded_source",
        "granularity": "account_instance_or_billing_item",
        "pagination_complete": True,
        "page_count": len(pages),
        "row_count": len(rows),
        "reported_amount_cny": str(reported),
        "currency": "CNY",
        "actual_task_cost_status": "unknown",
        "scope_authorization_verified": False,
        "inference_request_attribution_verified": False,
        "supplier_authenticity_verified": False,
        "account_bill_finality_verified": False,
        "charge_Evidence_created": False,
        "budget_reservations_released": False,
        "pages": [
            {
                "body_checksum": p.body_checksum,
                "body_bytes": p.body_bytes,
                "query_request_id_checksum": p.query_request_id_checksum,
            }
            for p in pages
        ],
        "rows": [
            {
                "row_key": r.row_key,
                "source_row_checksum": r.source_row_checksum,
                "amount_field": r.amount_field,
                "reported_amount_cny": str(r.reported_amount_cny),
            }
            for r in rows
        ],
    }
