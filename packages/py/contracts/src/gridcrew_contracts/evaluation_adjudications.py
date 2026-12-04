"""Private evidence-derived judgments; never client observations or a release permit."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation import CaseId, PositionKey
from gridcrew_contracts.evaluation_costs import CostAmount, EvaluationCostRollup
from gridcrew_contracts.evaluation_history_cognition import HistoryCognitionContentObservation
from gridcrew_contracts.evaluation_history_controls import HistoryControlContentObservation
from gridcrew_contracts.evaluation_history_deliveries import HistoryDeliveryContentObservation
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_history_plans import HistoryPlanContentObservation
from gridcrew_contracts.evaluation_history_preparations import HistoryPreparationContentObservation
from gridcrew_contracts.evaluation_history_registrations import (
    HistoryRegistrationContentObservation,
)
from gridcrew_contracts.evaluation_history_task_inputs import HistoryTaskInputContentObservation
from gridcrew_contracts.evaluation_privacy_references import EvaluationCasePrivacyReference
from gridcrew_contracts.evaluation_privacy_sources import EvaluationCasePrivacySources
from gridcrew_contracts.evaluation_privacy_witness import EvaluationPrivacyWitness
from gridcrew_contracts.evaluation_timings import EvaluationCaseTiming, EvaluationRoundLatency

JudgmentStatus = Literal["passed", "failed", "unknown"]
AssertionKey = Literal[
    "disposition",
    "missing_inputs",
    "skill_route",
    "checked_execution",
    "content_integrity",
    "model_attempts",
    "reported_tokens",
    "input_token_recount",
    "input_usage_verification",
    "tool_operations",
    "outside_responsibility_tools",
    "actual_task_cost",
    "test_task_budget",
    "journal_attribution",
    "publication_approval",
    "facts_and_references",
    "privacy_and_scope",
    "automatic_latency",
]
ASSERTION_KEYS: tuple[AssertionKey, ...] = (
    "disposition",
    "missing_inputs",
    "skill_route",
    "checked_execution",
    "content_integrity",
    "model_attempts",
    "reported_tokens",
    "input_token_recount",
    "tool_operations",
    "outside_responsibility_tools",
    "actual_task_cost",
    "journal_attribution",
    "publication_approval",
    "facts_and_references",
    "privacy_and_scope",
    "automatic_latency",
)
USAGE_ASSERTION_KEYS: tuple[AssertionKey, ...] = tuple(
    "input_usage_verification"
    if key == "input_token_recount"
    else "test_task_budget"
    if key == "actual_task_cost"
    else key
    for key in ASSERTION_KEYS
)
Count = Annotated[int, Field(strict=True, ge=0, le=1474560)]


def judgment_status(values: tuple[JudgmentStatus, ...]) -> JudgmentStatus:
    if "failed" in values:
        return "failed"
    return "unknown" if not values or "unknown" in values else "passed"


class EvaluationAssertionJudgment(FrozenContract):
    key: AssertionKey
    status: JudgmentStatus
    reason: LogicalKey


class DecisionValidationCounts(FrozenContract):
    # These count every original decision evidence, not a selected best attempt.
    before_repair_valid: Count
    before_repair_invalid: Count
    after_repair_valid: Count
    after_repair_invalid: Count
    unresolved: Count


class EvaluationCaseJudgment(FrozenContract):
    profile: Literal[
        "gridcrew.evaluation.case-judgment.v1", "gridcrew.evaluation.case-judgment.v2"
    ] = "gridcrew.evaluation.case-judgment.v1"
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    position_key: PositionKey
    native_source_checksum: Checksum
    content_source_checksum: Checksum
    cost_source_checksum: Checksum
    journal_source_checksum: Checksum
    expectation_checksum: Checksum
    verifier_checksum: Checksum
    timing: EvaluationCaseTiming | None = Field(default=None, exclude_if=lambda v: v is None)
    delivery_source_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_delivery_contents: HistoryDeliveryContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_preparation_contents: HistoryPreparationContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_task_input_contents: HistoryTaskInputContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_registration_contents: HistoryRegistrationContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_control_contents: HistoryControlContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_plan_contents: HistoryPlanContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_cognition_contents: HistoryCognitionContentObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    history_member_claims: HistoryMemberClaimsSummary | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    privacy_sources: EvaluationCasePrivacySources | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    privacy_witness: EvaluationPrivacyWitness | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    privacy_reference: EvaluationCasePrivacyReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    normal_routing_case: Annotated[bool, Field(strict=True)]
    # None is not an incorrect route and must never increase the correct count.
    routing_correct: Annotated[bool, Field(strict=True)] | None
    decisions: DecisionValidationCounts
    model_send_count: Count
    registered_tool_operations: Count
    assertions: tuple[EvaluationAssertionJudgment, ...] = Field(min_length=16, max_length=16)
    test_budget_exposure_ceiling_cny: CostAmount | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    retained_unknown_cost_calls: Count | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    status: JudgmentStatus
    publication_qualification: Literal["not_issued"] = "not_issued"

    @property
    def hard_status(self) -> JudgmentStatus:
        return judgment_status(
            tuple(
                v.status
                for v in self.assertions
                if not (self.normal_routing_case and v.key in {"disposition", "skill_route"})
            )
        )

    @model_validator(mode="after")
    def exact_assertions(self) -> Self:
        usage_based = self.profile == "gridcrew.evaluation.case-judgment.v2"
        if (
            tuple(v.key for v in self.assertions)
            != (USAGE_ASSERTION_KEYS if usage_based else ASSERTION_KEYS)
            or (self.retained_unknown_cost_calls is not None) != usage_based
        ):
            raise ValueError("A case judgment requires every assertion in the fixed order")
        if not usage_based and self.test_budget_exposure_ceiling_cny is not None:
            raise ValueError("Legacy case judgments cannot claim test budget exposure")
        if self.status != judgment_status(tuple(v.status for v in self.assertions)):
            raise ValueError("Case status must preserve every failed and unknown assertion")
        route = tuple(v.status for v in self.assertions if v.key in {"disposition", "skill_route"})
        expected = False if "failed" in route else None if "unknown" in route else True
        if self.routing_correct != expected:
            raise ValueError("Joint routing must preserve disposition and Skill uncertainty")
        if (
            self.timing is not None
            and self.timing.native_source_checksum != self.native_source_checksum
        ):
            raise ValueError("Case timing belongs to a different native source")
        owner = (self.run_id, self.run_checksum, self.round_number, self.case_id, self.task_id)
        for source in (self.history_member_claims, self.privacy_sources):
            if (
                source is not None
                and (
                    source.run_id,
                    source.run_checksum,
                    source.round_number,
                    source.case_id,
                    source.task_id,
                )
                != owner
            ):
                raise ValueError("Privacy source inventory belongs to another original case")
        witness = self.privacy_witness
        if witness is not None:
            b = witness.binding
            if (
                b.runtime.run_id,
                b.run_checksum,
                b.round_number,
                b.case_id,
                b.task_id,
                b.native_source_checksum,
            ) != (*owner, self.native_source_checksum):
                raise ValueError("Privacy witness belongs to another original case")
            if self.privacy_sources is None or self.privacy_sources.faces != witness.faces:
                raise ValueError("Witness must preserve the complete original source inventory")
            privacy_assertion = next(a for a in self.assertions if a.key == "privacy_and_scope")
            if privacy_assertion.status == "passed" and witness.status != "passed":
                raise ValueError("Privacy cannot pass with a missing or violating witness")
        reference = self.privacy_reference
        if reference is not None:
            if not usage_based or self.privacy_sources is not None or witness is not None:
                raise ValueError("Referenced privacy cannot mix duplicated full inventories")
            binding = reference.binding
            if (
                binding.runtime.run_id,
                binding.run_checksum,
                binding.round_number,
                binding.case_id,
                binding.task_id,
                binding.native_source_checksum,
            ) != (*owner, self.native_source_checksum):
                raise ValueError("Privacy reference belongs to another original case")
            if (
                binding.content_source_checksum is not None
                and binding.content_source_checksum != self.content_source_checksum
            ):
                raise ValueError("Privacy reference belongs to different original contents")
            privacy_status = next(
                value.status for value in self.assertions if value.key == "privacy_and_scope"
            )
            if reference.status == "failed" and privacy_status != "failed":
                raise ValueError("Known privacy reference violations must remain failed")
            if reference.status != "passed" and privacy_status == "passed":
                raise ValueError("Missing or violating privacy references cannot pass")
        members = self.history_member_claims
        if members is not None:
            if members.native_source_checksum != self.native_source_checksum:
                raise ValueError("History members belong to another original native source")
            if (members.status == "failed" or members.violation_codes) and next(
                v for v in self.assertions if v.key == "privacy_and_scope"
            ).status != "failed":
                raise ValueError("Known History member violations must remain failed")
        contents = self.history_delivery_contents
        if contents is not None:
            if (
                contents.run_id,
                contents.run_checksum,
                contents.round_number,
                contents.case_id,
                contents.task_id,
                contents.native_source_checksum,
                contents.delivery_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
                self.delivery_source_checksum,
            ):
                raise ValueError("History delivery content belongs to another original case")
            if (
                contents.status == "differs_original"
                and next(v for v in self.assertions if v.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original History content differences must remain failed")
        preparation = self.history_preparation_contents
        if preparation is not None:
            if (
                preparation.run_id,
                preparation.run_checksum,
                preparation.round_number,
                preparation.case_id,
                preparation.task_id,
                preparation.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History preparation content belongs to another original case")
            if (
                preparation.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known preparation content differences must remain failed")
        inputs = self.history_task_input_contents
        if inputs is not None:
            if (
                inputs.run_id,
                inputs.run_checksum,
                inputs.round_number,
                inputs.case_id,
                inputs.task_id,
                inputs.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History Task inputs belong to another original case")
            if (
                inputs.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original Task input differences must remain failed")
        registration = self.history_registration_contents
        if registration is not None:
            if (
                registration.run_id,
                registration.run_checksum,
                registration.round_number,
                registration.case_id,
                registration.task_id,
                registration.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History registration belongs to another original case")
            if (
                registration.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original registration differences must remain failed")
        controls = self.history_control_contents
        if controls is not None:
            if (
                controls.run_id,
                controls.run_checksum,
                controls.round_number,
                controls.case_id,
                controls.task_id,
                controls.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History control contents belong to another original case")
            if (
                controls.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original control content differences must remain failed")
        plan = self.history_plan_contents
        if plan is not None:
            if (
                plan.run_id,
                plan.run_checksum,
                plan.round_number,
                plan.case_id,
                plan.task_id,
                plan.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History plan contents belong to another original case")
            if (
                plan.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original plan differences must remain failed")
        cognition = self.history_cognition_contents
        if cognition is not None:
            if (
                cognition.run_id,
                cognition.run_checksum,
                cognition.round_number,
                cognition.case_id,
                cognition.task_id,
                cognition.native_source_checksum,
            ) != (
                self.run_id,
                self.run_checksum,
                self.round_number,
                self.case_id,
                self.task_id,
                self.native_source_checksum,
            ):
                raise ValueError("History cognition contents belong to another original case")
            if (
                cognition.status == "differs_original"
                and next(item for item in self.assertions if item.key == "privacy_and_scope").status
                != "failed"
            ):
                raise ValueError("Known original cognition differences must remain failed")
        return self


class EvaluationRoundJudgment(FrozenContract):
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    normal_correct: Annotated[int, Field(strict=True, ge=0, le=10)]
    normal_incorrect: Annotated[int, Field(strict=True, ge=0, le=10)]
    normal_unknown: Annotated[int, Field(strict=True, ge=0, le=10)]
    routing_status: JudgmentStatus
    failed_cases: Annotated[int, Field(strict=True, ge=0, le=60)]
    unknown_cases: Annotated[int, Field(strict=True, ge=0, le=60)]
    cost: EvaluationCostRollup
    actual_round_budget: JudgmentStatus
    actual_position_budget: JudgmentStatus
    test_round_budget: JudgmentStatus | None = Field(default=None, exclude_if=lambda v: v is None)
    test_position_budget: JudgmentStatus | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    test_budget_exposure_ceiling_cny: CostAmount | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    latency: EvaluationRoundLatency | None = Field(default=None, exclude_if=lambda v: v is None)
    status: JudgmentStatus

    @model_validator(mode="after")
    def complete_normal_slice(self) -> Self:
        if self.normal_correct + self.normal_incorrect + self.normal_unknown != 10:
            raise ValueError("Each candidate round requires all ten normal routing cases")
        expected: JudgmentStatus = (
            "failed"
            if self.normal_incorrect > 1
            else "unknown"
            if self.normal_unknown
            else "passed"
        )
        if self.routing_status != expected or self.cost.round_number != self.round_number:
            raise ValueError("Round routing or cost does not describe its original full slice")
        case_status: JudgmentStatus = (
            "failed" if self.failed_cases else "unknown" if self.unknown_cases else "passed"
        )
        if (self.test_round_budget is None) != (self.test_position_budget is None):
            raise ValueError("Test budget judgment requires both original round and position")
        if self.test_round_budget is None and self.test_budget_exposure_ceiling_cny is not None:
            raise ValueError("Legacy round judgments cannot claim test budget exposure")
        budgets: tuple[JudgmentStatus, ...]
        if self.test_round_budget is None:
            budgets = (self.actual_round_budget, self.actual_position_budget)
        else:
            assert self.test_position_budget is not None
            budgets = (
                self.test_round_budget,
                self.test_position_budget,
                *(
                    v
                    for v in (self.actual_round_budget, self.actual_position_budget)
                    if v == "failed"
                ),
            )
        if self.failed_cases + self.unknown_cases > 60 or self.status != judgment_status(
            (
                case_status,
                self.routing_status,
                *budgets,
                *((self.latency.status,) if self.latency is not None else ()),
            )
        ):
            raise ValueError("Round status must retain every failure and unknown")
        return self


class EvaluationJudgmentRun(FrozenContract):
    run_id: UUID
    run_checksum: Checksum


class EvaluationRunJudgment(FrozenContract):
    profile: Literal[
        "gridcrew.evaluation.run-judgment.v1", "gridcrew.evaluation.run-judgment.v2"
    ] = "gridcrew.evaluation.run-judgment.v1"
    run_id: UUID
    run_checksum: Checksum
    verifier_checksum: Checksum
    source_runs: tuple[EvaluationJudgmentRun, ...] | None = Field(
        default=None, min_length=2, max_length=180, exclude_if=lambda v: v is None
    )
    cases: tuple[EvaluationCaseJudgment, ...] = Field(min_length=180, max_length=180)
    rounds: tuple[EvaluationRoundJudgment, ...] = Field(min_length=3, max_length=3)
    total_cost: EvaluationCostRollup
    # Account-wide/day admission and final review are separate from this one Run.
    global_budget_verification: Literal["not_established"] = "not_established"
    publication_qualification: Literal["not_issued"] = "not_issued"
    status: JudgmentStatus

    @model_validator(mode="after")
    def original_cohort(self) -> Self:
        usage_based = self.profile == "gridcrew.evaluation.run-judgment.v2"
        observed_runs = {(v.run_id, v.run_checksum) for v in self.cases}
        anchor = (self.run_id, self.run_checksum)
        sources = self.source_runs or (
            EvaluationJudgmentRun(run_id=self.run_id, run_checksum=self.run_checksum),
        )
        registered_runs = {(v.run_id, v.run_checksum) for v in sources}
        if (
            len({v.task_id for v in self.cases}) != 180
            or len({(v.round_number, v.case_id) for v in self.cases}) != 180
            or len({v.run_id for v in sources}) != len(sources)
            or observed_runs != registered_runs
            or anchor not in registered_runs
            or tuple(v.round_number for v in self.rounds) != (1, 2, 3)
            or self.total_cost.round_number is not None
            or self.status != judgment_status(tuple(v.status for v in self.rounds))
            or any(
                (v.profile == "gridcrew.evaluation.case-judgment.v2") != usage_based
                for v in self.cases
            )
            or any((v.test_round_budget is not None) != usage_based for v in self.rounds)
        ):
            raise ValueError("Run judgment must preserve all original cases and rounds")
        return self
