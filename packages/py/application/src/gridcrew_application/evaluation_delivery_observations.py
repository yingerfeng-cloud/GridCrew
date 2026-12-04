"""Project frozen requested locators from actual delivered values, never expected values."""

import base64
import hashlib
from collections.abc import Mapping
from uuid import UUID

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.delivery_review import DeliveryReviewOutput
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsOutput
from gridcrew_contracts.evaluation import (
    CandidateCaseExpectation,
    ObservedFact,
    SyntheticFixtureReference,
    canonical_fact,
)
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2, FileVerificationOutputV2
from gridcrew_contracts.file_inspection_v3 import (
    FileInspectionOutputV3,
    FileVerificationOutputV3,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.platform_skills import (
    DocumentCitationOutput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_delivery_reader import DeliveryDocument
from pydantic import JsonValue

from gridcrew_application import InvalidMutation


def _field(raw: bytes, locator: str) -> JsonValue:
    value = decode_json(raw.decode("utf-8"), max_bytes=65536)
    if locator == "$record_count":
        records = value.get("records") if isinstance(value, dict) else value
        if not isinstance(records, list):
            raise ValueError("No delivered record collection")
        return len(records)
    for key in locator.split("."):
        if isinstance(value, dict):
            value = value[key]
        elif isinstance(value, list) and key.isdecimal():
            value = value[int(key)]
        else:
            raise ValueError("No delivered field")
    return value


def _complete_quote(value: DocumentCitationOutput) -> bytes | None:
    # cite_document joins splitlines() with LF. Reconstruct only that known
    # line-ending normalization, accepting a candidate solely by the original
    # complete-source SHA and full line range, never by an expected field value.
    if value.start_line != 1:
        return None
    lines = value.excerpt.split("\n")
    candidates = [value.excerpt.encode("utf-8")]
    candidates.extend(
        (ending.join(lines) + terminal).encode("utf-8")
        for ending in ("\n", "\r\n", "\r")
        for terminal in ("", ending)
    )
    for raw in candidates:
        if (
            hashlib.sha256(raw).hexdigest() == value.checksum
            and len(raw.decode("utf-8").splitlines()) == value.end_line
        ):
            return raw
    return None


def observe_delivered_values(
    document: DeliveryDocument,
    outputs: Mapping[UUID, FrozenContract],
    dataset: EvaluationDatasetSnapshot,
    expectation: CandidateCaseExpectation,
) -> tuple[
    tuple[SyntheticFixtureReference, ...],
    tuple[ObservedFact, ...],
    tuple[UUID, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    """The requested keys select observations, while all values come from actual output.

    A file inspection's input is not its output body. Reading that input to fill an
    absent name/count would falsely claim it had been delivered. Document read
    bodies and complete JSON excerpts are actually delivered by their output refs.
    """
    actual: dict[tuple[str, int, str], dict[str, JsonValue]] = {}
    bodies: dict[tuple[str, int, str], list[bytes]] = {}
    references: set[SyntheticFixtureReference] = set()
    opaque: set[tuple[str, int, str]] = set()
    unmapped: list[UUID] = []
    expanded: list[tuple[UUID, FrozenContract]] = []
    for step in document.results:
        output = outputs[step.receipt.execution_id]
        if type(output) is DeliveryReviewOutput:
            expanded.extend(
                (step.receipt.execution_id, value) for value in (output.delivery, output.source)
            )
        else:
            expanded.append((step.receipt.execution_id, output))
    for result_id, output in expanded:
        fixtures = []
        body: bytes | None = None
        values: dict[str, JsonValue] = {}
        if type(output) in {
            FileInspectionOutputV2,
            FileVerificationOutputV2,
            FileInspectionOutputV3,
            FileVerificationOutputV3,
        }:
            assert isinstance(output, (FileInspectionOutputV2, FileVerificationOutputV2))
            fixtures = [f for f in dataset.fixtures if f.artifact == output.artifact]
            values = {"$sha256": output.artifact.checksum, "$byte_length": output.size_bytes}
            if output.record_count is not None:
                values["$record_count"] = output.record_count
            if isinstance(output, (FileInspectionOutputV3, FileVerificationOutputV3)):
                for fact in output.facts:
                    parsed = decode_json(fact.value_json, max_bytes=8192)
                    if fact.locator in values and canonical_fact(
                        values[fact.locator]
                    ) != canonical_fact(parsed):
                        raise InvalidMutation("Delivered facts contradict their source metadata")
                    values[fact.locator] = parsed
        elif isinstance(output, (FileInspectionOutput, FileVerificationOutput)):
            fixtures = [f for f in dataset.fixtures if f.artifact == output.artifact]
            values = {"$sha256": output.artifact.checksum, "$byte_length": output.size_bytes}
        elif isinstance(output, (DocumentReadOutput, DocumentCitationOutput, DocumentFactsOutput)):
            fixtures = [
                f
                for f in dataset.fixtures
                if (f.fixture_key, f.source_version, f.checksum)
                == (output.document_key, output.document_version, output.checksum)
            ]
            values = {"$sha256": output.checksum}
            if isinstance(output, DocumentReadOutput):
                body = base64.b64decode(output.content_base64, validate=True)
                if (
                    hashlib.sha256(body).hexdigest() != output.checksum
                    or len(body) != output.size_bytes
                ):
                    raise InvalidMutation("Delivered document body differs from its actual receipt")
                values["$byte_length"] = output.size_bytes
            elif isinstance(output, DocumentCitationOutput):
                body = _complete_quote(output)
                # A quotation only establishes whole-body metadata when it is
                # itself the complete pinned source; never hash a partial quote.
                if body is not None:
                    values["$byte_length"] = len(body)
            else:
                values["$byte_length"] = output.size_bytes
                for fact in output.facts:
                    parsed = decode_json(fact.value_json, max_bytes=8192)
                    if fact.locator in values and canonical_fact(
                        values[fact.locator]
                    ) != canonical_fact(parsed):
                        raise InvalidMutation("Delivered facts contradict their source metadata")
                    values[fact.locator] = parsed
        else:
            unmapped.append(result_id)
            continue
        if len(fixtures) != 1:
            unmapped.append(result_id)
            continue
        f = fixtures[0]
        key = (f.fixture_key, f.source_version, f.checksum)
        references.add(
            SyntheticFixtureReference(
                fixture_key=f.fixture_key, version=f.source_version, checksum=f.checksum
            )
        )
        seen = actual.setdefault(key, {})
        for locator, value in values.items():
            if locator in seen and canonical_fact(seen[locator]) != canonical_fact(value):
                raise InvalidMutation("Delivered result metadata contradicts another result")
            seen[locator] = value
        if body is not None:
            bodies.setdefault(key, []).append(body)
        elif isinstance(output, DocumentCitationOutput):
            opaque.add(key)
    facts = []
    missing = []
    unobservable = []
    for requested in expectation.expected_facts:
        key = (requested.source.fixture_key, requested.source.version, requested.source.checksum)
        found: list[JsonValue] = []
        if requested.locator in actual.get(key, {}):
            found.append(actual[key][requested.locator])
        elif not requested.locator.startswith("$") or requested.locator == "$record_count":
            for body in bodies.get(key, []):
                try:
                    found.append(_field(body, requested.locator))
                except (ValueError, KeyError, IndexError, UnicodeError):
                    continue
        if not found:
            if key in opaque:
                unobservable.append(requested.fact_key)
            else:
                missing.append(requested.fact_key)
        else:
            normalized = {canonical_fact(v) for v in found}
            if len(normalized) != 1:
                raise InvalidMutation("Delivered quotations disagree on a requested fact")
            facts.append(ObservedFact(fact_key=requested.fact_key, value_json=normalized.pop()))
    return (
        tuple(sorted(references, key=lambda r: (r.fixture_key, r.version, r.checksum))),
        tuple(facts),
        tuple(dict.fromkeys(unmapped)),
        tuple(missing),
        tuple(unobservable),
    )
