"""Bounded delivery reconciliation over two actual, previously governed document reads."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, LogicalKey
from gridcrew_contracts.document_facts import (
    DocumentFactsInput,
    DocumentFactsOutput,
    DocumentFactValue,
    FactLocator,
)

DELIVERY_REVIEW_SKILL_BINDING = "gridcrew.m3.delivery.review.skill.v1"
type Comparison = Literal["exact", "number", "timestamp"]
type ComparisonStatus = Literal["match", "mismatch", "unverifiable"]


class DeliveryComparison(FrozenContract):
    delivery_locator: FactLocator
    source_locator: FactLocator
    comparison: Comparison = "exact"


class DeliveryReviewInput(FrozenContract):
    """Step keys must name this step's two actual Document Tool dependencies.

    The document parameters also select which original facts are delivered. They
    contain no asserted values, expected answer, execution permit or raw content.
    """

    delivery_step: LogicalKey
    source_step: LogicalKey
    delivery: DocumentFactsInput
    source: DocumentFactsInput
    comparisons: tuple[DeliveryComparison, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def exact_source_paths(self) -> Self:
        pairs = [(c.delivery_locator, c.source_locator) for c in self.comparisons]
        if (
            self.delivery_step == self.source_step
            or self.delivery.document == self.source.document
            or len(set(pairs)) != len(pairs)
            or any(
                c.delivery_locator not in self.delivery.locators
                or c.source_locator not in self.source.locators
                for c in self.comparisons
            )
        ):
            raise ValueError("Review requires distinct reads and unique, explicitly selected facts")
        return self


class DeliveryFieldReview(FrozenContract):
    delivery: DocumentFactValue
    source: DocumentFactValue
    comparison: Comparison
    status: ComparisonStatus


class DeliveryReferenceReview(FrozenContract):
    locator: Annotated[str, Field(min_length=1, max_length=256)]
    status: Literal["resolved", "unresolved", "unverifiable"]


class DeliveryReviewOutput(FrozenContract):
    profile: Literal["gridcrew.delivery.review.v1"] = "gridcrew.delivery.review.v1"
    delivery: DocumentFactsOutput
    source: DocumentFactsOutput
    comparisons: tuple[DeliveryFieldReview, ...] = Field(min_length=1, max_length=8)
    references: tuple[DeliveryReferenceReview, ...] = Field(min_length=1, max_length=16)
    # This is deliberately scoped to the declared JSON reference format, not
    # arbitrary text/URLs or an assertion that an entire business Task succeeded.
    reference_format: Literal["gridcrew.document-reference-json.v1"] = (
        "gridcrew.document-reference-json.v1"
    )
    consistent: Annotated[bool, Field(strict=True)]

    @model_validator(mode="after")
    def grounded_summary(self) -> Self:
        left = {f.locator: f for f in self.delivery.facts}
        right = {f.locator: f for f in self.source.facts}
        if any(
            left.get(c.delivery.locator) != c.delivery or right.get(c.source.locator) != c.source
            for c in self.comparisons
        ) or self.consistent != (
            all(c.status == "match" for c in self.comparisons)
            and all(r.status == "resolved" for r in self.references)
        ):
            raise ValueError("Review summary must agree with its exact source facts and checks")
        return self
