"""Pure reconciliation: no network, model, workflow transitions or permission bypass."""

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.delivery_review import (
    Comparison,
    ComparisonStatus,
    DeliveryFieldReview,
    DeliveryReferenceReview,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.json_values import decode_json
from pydantic import JsonValue

from gridcrew_application.document_facts import extract_document_facts


class DeliveryReviewError(ValueError):
    """Stable reason only: never retain original document content in errors."""


class _ReadResult:
    def __init__(self, parameters: DocumentReadInput, result: DocumentReadOutput) -> None:
        self.parameters, self.result = parameters, result

    async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
        if request != self.parameters:
            raise DeliveryReviewError("review_document_identity_mismatch")
        return self.result


def _compare(left: str, right: str, comparison: Comparison) -> ComparisonStatus:
    if comparison == "exact":
        return "match" if left == right else "mismatch"
    a, b = decode_json(left, max_bytes=8192), decode_json(right, max_bytes=8192)
    if comparison == "number":
        if type(a) not in (int, float) or type(b) not in (int, float):
            return "unverifiable"
        return "match" if Decimal(str(a)) == Decimal(str(b)) else "mismatch"
    if not isinstance(a, str) or not isinstance(b, str):
        return "unverifiable"
    try:
        first, second = datetime.fromisoformat(a), datetime.fromisoformat(b)
    except ValueError:
        return "unverifiable"
    if first.utcoffset() is None or second.utcoffset() is None:
        return "unverifiable"
    return "match" if first == second else "mismatch"


def _lossless_fact(raw: bytes, locator: str, value_json: str) -> bool:
    if locator.startswith("$"):
        return True  # Metadata is computed from verified bytes, not a parsed JSON number.
    # The shared fact format uses JSON numbers. Never accept a comparison after
    # binary-float parsing has rounded away an original decimal difference.
    original: object = json.loads(raw, parse_float=Decimal)
    for key in locator.split("."):
        if isinstance(original, dict):
            original = original[key]
        elif isinstance(original, list) and key.isdecimal():
            original = original[int(key)]
        else:
            return False
    canonical: object = json.loads(value_json, parse_float=Decimal)
    return original == canonical


def _references(raw: JsonValue, source: DocumentReadOutput) -> tuple[DeliveryReferenceReview, ...]:
    """Walk bounded JSON references, preserving malformed/unknown reference failures.

    Recognized references have source_key/source_version or
    document_key/document_version, with an optional source_checksum/checksum/
    expected_checksum. A refs/references/citations collection with opaque
    members is unverifiable, never silently a successful empty reference list.
    """
    checks: list[DeliveryReferenceReview] = []

    def add(path: str, status: str) -> None:
        if len(checks) >= 16 or len(path) > 256:
            raise DeliveryReviewError("review_reference_bound")
        checks.append(DeliveryReferenceReview.model_validate({"locator": path, "status": status}))

    def walk(value: JsonValue, path: str, *, declared: bool = False) -> None:
        if isinstance(value, dict):
            found = False
            for key, version in (
                ("source_key", "source_version"),
                ("document_key", "document_version"),
            ):
                if key not in value and version not in value:
                    continue
                found = True
                name, number = value.get(key), value.get(version)
                sums = [
                    value[k]
                    for k in ("source_checksum", "checksum", "expected_checksum")
                    if k in value
                ]
                if (
                    not isinstance(name, str)
                    or type(number) is not int
                    or number < 1
                    or any(
                        not isinstance(s, str)
                        or len(s) != 64
                        or any(c not in "0123456789abcdef" for c in s)
                        for s in sums
                    )
                ):
                    add(path, "unverifiable")
                else:
                    add(
                        path,
                        "resolved"
                        if (name, number) == (source.document_key, source.document_version)
                        and all(s == source.checksum for s in sums)
                        else "unresolved",
                    )
            if declared and not found:
                add(path, "unverifiable")
            for key, child in value.items():
                if key in {"refs", "references", "citations"}:
                    if not isinstance(child, list) or not child:
                        add(path + "." + key, "unverifiable")
                    else:
                        for index, member in enumerate(child):
                            walk(member, f"{path}.{key}.{index}", declared=True)
                elif isinstance(child, (list, dict)):
                    walk(child, path + "." + key)
        elif isinstance(value, list):
            for index, member in enumerate(value):
                walk(member, f"{path}.{index}")
        elif declared:
            add(path, "unverifiable")

    walk(raw, "$receipt")
    if not checks:
        add("$receipt", "unverifiable")
    return tuple(checks)


async def review_delivery(
    request: DeliveryReviewInput, prior: Mapping[str, FrozenContract]
) -> DeliveryReviewOutput:
    """The caller must reconstruct/reauthorize these exact two original Tool receipts."""
    request = DeliveryReviewInput.model_validate_json(request.model_dump_json(), strict=True)
    if set(prior) != {request.delivery_step, request.source_step}:
        raise DeliveryReviewError("review_requires_exact_read_dependencies")
    delivery, source = prior[request.delivery_step], prior[request.source_step]
    if type(delivery) is not DocumentReadOutput or type(source) is not DocumentReadOutput:
        raise DeliveryReviewError("review_requires_actual_document_read_outputs")
    # No fabricated values or model-authored field assertions enter the result.
    delivery_facts = await extract_document_facts(
        request.delivery, _ReadResult(request.delivery.document, delivery)
    )
    source_facts = await extract_document_facts(
        request.source, _ReadResult(request.source.document, source)
    )
    try:
        raw = base64.b64decode(delivery.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise DeliveryReviewError("review_source_encoding") from None
    if len(raw) != delivery.size_bytes or hashlib.sha256(raw).hexdigest() != delivery.checksum:
        raise DeliveryReviewError("review_source_bytes_mismatch")
    body = decode_json(raw, max_bytes=65536)
    if not isinstance(body, dict):
        raise DeliveryReviewError("review_receipt_requires_json_object")
    left = {f.locator: f for f in delivery_facts.facts}
    right = {f.locator: f for f in source_facts.facts}
    source_raw = base64.b64decode(source.content_base64, validate=True)
    comparisons = tuple(
        DeliveryFieldReview(
            delivery=left[c.delivery_locator],
            source=right[c.source_locator],
            comparison=c.comparison,
            status=_compare(
                left[c.delivery_locator].value_json,
                right[c.source_locator].value_json,
                c.comparison,
            )
            if (
                _lossless_fact(raw, c.delivery_locator, left[c.delivery_locator].value_json)
                and _lossless_fact(source_raw, c.source_locator, right[c.source_locator].value_json)
            )
            else "unverifiable",
        )
        for c in request.comparisons
    )
    references = _references(body, source)
    return DeliveryReviewOutput(
        delivery=delivery_facts,
        source=source_facts,
        comparisons=comparisons,
        references=references,
        consistent=all(c.status == "match" for c in comparisons)
        and all(r.status == "resolved" for r in references),
    )
