"""Actual byte/fact reconciliation, explicitly software tests rather than model acceptance."""

import base64
import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gridcrew_application.delivery_review import DeliveryReviewError, review_delivery
from gridcrew_application.document_facts import DocumentFactsError
from gridcrew_contracts.delivery_review import (
    DeliveryComparison,
    DeliveryReviewInput,
    DeliveryReviewOutput,
)
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput
from pydantic import ValidationError


def read_result(key: str, body: object) -> DocumentReadOutput:
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    return DocumentReadOutput(
        request_key=uuid4().hex,
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=key,
        document_version=1,
        checksum=hashlib.sha256(raw).hexdigest(),
        media_type="application/json",
        size_bytes=len(raw),
        content_base64=base64.b64encode(raw).decode(),
        data_time=datetime(2026, 11, 12, tzinfo=UTC),
    )


def fixture(
    *,
    delivery_updates: dict[str, object] | None = None,
    source_updates: dict[str, object] | None = None,
    quantity_comparison: str = "number",
) -> tuple[DeliveryReviewInput, dict[str, DocumentReadOutput]]:
    source: dict[str, object] = {"quantity": 42, "unit": "MWh", "data_time": "2026-11-12T00:00:00Z"}
    source.update(source_updates or {})
    source_read = read_result("source.example", source)
    delivery: dict[str, object] = {
        "source_key": source_read.document_key,
        "source_version": 1,
        "source_checksum": source_read.checksum,
        "quantity": 42.0,
        "unit": "MWh",
        "data_time": "2026-11-12T08:00:00+08:00",
    }
    delivery.update(delivery_updates or {})
    delivery_read = read_result("delivery.example", delivery)

    def facts(value: DocumentReadOutput) -> DocumentFactsInput:
        return DocumentFactsInput(
            document=DocumentReadInput(
                document_key=value.document_key,
                document_version=1,
                expected_checksum=value.checksum,
            ),
            locators=("$sha256", "$byte_length", "quantity", "unit", "data_time"),
        )

    request = DeliveryReviewInput.model_validate(
        {
            "delivery_step": "read.delivery",
            "source_step": "read.source",
            "delivery": facts(delivery_read),
            "source": facts(source_read),
            "comparisons": (
                {
                    "delivery_locator": "quantity",
                    "source_locator": "quantity",
                    "comparison": quantity_comparison,
                },
                {"delivery_locator": "unit", "source_locator": "unit", "comparison": "exact"},
                {
                    "delivery_locator": "data_time",
                    "source_locator": "data_time",
                    "comparison": "timestamp",
                },
            ),
        }
    )
    return request, {request.delivery_step: delivery_read, request.source_step: source_read}


async def test_actual_values_reference_sha_and_equivalent_timestamps_are_reconciled() -> None:
    request, prior = fixture()
    output = await review_delivery(request, prior)
    assert output.consistent
    assert all(c.status == "match" for c in output.comparisons)
    assert output.references[0].status == "resolved"
    assert output.delivery.receipt_id == prior[request.delivery_step].receipt_id
    assert output.source.receipt_id == prior[request.source_step].receipt_id
    assert {f.locator: f.value_json for f in output.delivery.facts}["quantity"] == "42.0"
    assert output == DeliveryReviewOutput.model_validate_json(output.model_dump_json(), strict=True)


@pytest.mark.parametrize(
    "updates,index",
    [
        ({"quantity": 43}, 0),
        ({"unit": "kWh"}, 1),
        ({"data_time": "2026-11-13T00:00:00Z"}, 2),
    ],
)
async def test_real_field_differences_are_reported_without_mutating_source(
    updates: dict[str, object], index: int
) -> None:
    request, prior = fixture(delivery_updates=updates)
    before = {k: v.model_dump_json() for k, v in prior.items()}
    output = await review_delivery(request, prior)
    assert not output.consistent and output.comparisons[index].status == "mismatch"
    assert before == {k: v.model_dump_json() for k, v in prior.items()}


@pytest.mark.parametrize(
    "updates,index",
    [
        ({"quantity": True}, 0),
        ({"quantity": "42"}, 0),
        ({"data_time": "2026-11-12T00:00:00"}, 2),
        ({"data_time": "not-a-time"}, 2),
    ],
)
async def test_ambiguous_values_are_not_interpreted_as_verified_facts(
    updates: dict[str, object], index: int
) -> None:
    request, prior = fixture(delivery_updates=updates)
    output = await review_delivery(request, prior)
    assert not output.consistent and output.comparisons[index].status == "unverifiable"


async def test_exact_comparison_preserves_json_type_instead_of_python_bool_numeric_equality() -> (
    None
):
    request, prior = fixture(
        delivery_updates={"quantity": True},
        source_updates={"quantity": 1},
        quantity_comparison="exact",
    )
    assert (await review_delivery(request, prior)).comparisons[0].status == "mismatch"


@pytest.mark.parametrize(
    "updates,status",
    [
        ({"source_version": 2}, "unresolved"),
        ({"source_key": "other.source"}, "unresolved"),
        ({"source_checksum": "0" * 64}, "unresolved"),
        ({"source_version": True}, "unverifiable"),
        ({"source_checksum": "invalid"}, "unverifiable"),
        ({"references": ["opaque-text-reference"]}, "unverifiable"),
        ({"details": {"document_key": "other.source", "document_version": 1}}, "unresolved"),
        ({"citations": [{"url": "https://example.invalid/source"}]}, "unverifiable"),
    ],
)
async def test_unknown_missing_and_unresolvable_references_prevent_consistent_result(
    updates: dict[str, object], status: str
) -> None:
    request, prior = fixture(delivery_updates=updates)
    output = await review_delivery(request, prior)
    assert not output.consistent and status in {r.status for r in output.references}


async def test_every_reference_is_checked_including_later_references() -> None:
    request, prior = fixture(
        delivery_updates={
            "references": [
                {"document_key": "source.example", "document_version": 1},
                {"document_key": "source.example", "document_version": 2},
            ]
        }
    )
    assert all(not locator.startswith("references") for locator in request.delivery.locators)
    output = await review_delivery(request, prior)
    assert [r.status for r in output.references] == ["resolved", "resolved", "unresolved"]
    assert not output.consistent


async def test_too_many_references_stop_instead_of_truncating_bad_later_reference() -> None:
    request, prior = fixture(
        delivery_updates={
            "references": [
                {"document_key": "source.example", "document_version": 1} for _ in range(16)
            ]
        }
    )
    with pytest.raises(DeliveryReviewError, match="review_reference_bound"):
        await review_delivery(request, prior)


@pytest.mark.parametrize("wrong", ["missing", "extra", "swapped", "bytes", "receipt_identity"])
async def test_review_requires_exact_prior_results_and_original_bytes(wrong: str) -> None:
    request, prior = fixture()
    if wrong == "missing":
        del prior[request.source_step]
    elif wrong == "extra":
        prior["not.a.dependency"] = prior[request.source_step]
    elif wrong == "swapped":
        prior[request.source_step], prior[request.delivery_step] = (
            prior[request.delivery_step],
            prior[request.source_step],
        )
    elif wrong == "bytes":
        prior[request.delivery_step] = prior[request.delivery_step].model_copy(
            update={"content_base64": base64.b64encode(b'{"quantity":0}').decode()}
        )
    else:
        prior[request.source_step] = prior[request.source_step].model_copy(
            update={"document_version": 2}
        )
    with pytest.raises((DeliveryReviewError, DocumentFactsError)):
        await review_delivery(request, prior)


async def test_summary_cannot_be_relabelled_when_checks_found_difference() -> None:
    request, prior = fixture(delivery_updates={"quantity": 99})
    output = await review_delivery(request, prior)
    body = output.model_dump(mode="json")
    body["consistent"] = True
    with pytest.raises(ValidationError, match="summary"):
        DeliveryReviewOutput.model_validate(body)


def test_literal_expected_answer_and_unselected_fact_paths_are_not_input_fields() -> None:
    request, _ = fixture()
    body = request.model_dump(mode="json")
    body["expected_consistent"] = True
    with pytest.raises(ValidationError):
        DeliveryReviewInput.model_validate(body)
    body.pop("expected_consistent")
    body["comparisons"] = [
        DeliveryComparison(delivery_locator="missing", source_locator="quantity").model_dump()
    ]
    with pytest.raises(ValidationError, match="explicitly selected"):
        DeliveryReviewInput.model_validate(body)


def test_new_role_is_uniquely_identified_without_changing_legacy_role_matches() -> None:
    from gridcrew_application.position_blueprints import (
        match_platform_position_template,
        platform_position_templates,
    )
    from gridcrew_contracts.delivery_review import DELIVERY_REVIEW_SKILL_BINDING
    from gridcrew_contracts.document_tool_dispatches import DOCUMENT_TOOL_BINDING

    old = platform_position_templates(version=5)
    new = platform_position_templates(version=6)
    for source in (*old, *new):
        assert (
            match_platform_position_template(
                source.responsibilities, source.prohibited_goals, source.escalation_rules
            )
            == source
        )
    review = next(s for s in new if s.key == "delivery_review")
    assert {(r.kind, r.binding_id) for r in review.capability_requirements if r.required} >= {
        ("skill", DELIVERY_REVIEW_SKILL_BINDING),
        ("tool", DOCUMENT_TOOL_BINDING),
    }


def test_review_has_zero_external_operations_and_uses_the_same_deployment_catalog() -> None:
    from gridcrew_domain.assembly import AssetKind
    from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
    from gridcrew_tool_gateway.delivery_review_bindings import delivery_review_binding
    from gridcrew_tool_gateway.deployment_catalog import packaged_dependency_requirements

    binding = delivery_review_binding()
    contract = next(c for c in deployed_agent_contracts() if c.binding == binding)
    assert contract.effect == "read" and contract.tool_operations == 0
    assert packaged_dependency_requirements()[AssetKind.SKILL, binding.binding_id] == ()


@pytest.mark.parametrize("comparison", ["exact", "number"])
async def test_decimal_precision_loss_cannot_turn_distinct_original_numbers_into_a_match(
    comparison: str,
) -> None:
    request, prior = fixture(source_updates={"quantity": 1}, quantity_comparison=comparison)
    old = prior[request.delivery_step]
    raw = base64.b64decode(old.content_base64).replace(
        b'"quantity":42.0', b'"quantity":1.00000000000000001'
    )
    checksum = hashlib.sha256(raw).hexdigest()
    prior[request.delivery_step] = old.model_copy(
        update={
            "content_base64": base64.b64encode(raw).decode(),
            "size_bytes": len(raw),
            "checksum": checksum,
        }
    )
    request = request.model_copy(
        update={
            "delivery": request.delivery.model_copy(
                update={
                    "document": request.delivery.document.model_copy(
                        update={"expected_checksum": checksum}
                    )
                }
            )
        }
    )
    output = await review_delivery(request, prior)
    assert output.comparisons[0].status == "unverifiable" and not output.consistent


def test_all_packaged_skill_descriptions_are_available_without_claiming_live_execution() -> None:
    from gridcrew_api.registry_catalog import describe_registry_implementation
    from gridcrew_domain.assembly import AssetKind
    from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts

    for contract in deployed_agent_contracts():
        if contract.binding.kind == AssetKind.SKILL:
            description = describe_registry_implementation(contract.binding)
            assert description.availability == "packaged_runtime_unverified"
            assert description.implementation_digest == contract.binding.implementation_digest
