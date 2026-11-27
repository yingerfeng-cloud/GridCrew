"""Immutable evaluation configuration and per-case Task references, never a run verdict."""

from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation import CaseId, PositionKey
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpening
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyOpening
from gridcrew_contracts.evaluation_suites import DatasetVersionReference, FrozenEvaluationRules
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest

EVALUATION_RUN_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/evaluation-run/v1")
S09_RUNTIME_BINDING_PROFILE = "gridcrew.m3.synthetic.runtime-bindings.s09-publication.v1"
S09_RUNTIME_BINDING_CHECKSUM = "117eef7ae610e2add69f7f750a3d34a276cee06098a0820cbe6f387b2c8e7254"
REVIEW_CLAIM_RUNTIME_BINDING_PROFILE = "gridcrew.m3.synthetic.runtime-bindings.review-claims.v2"
REVIEW_CLAIM_RUNTIME_BINDING_CHECKSUM = (
    "cea394bff04f3a5d63dd09184ccdcb64f6dc845d8f1268560226f5fda4b3a4ab"
)


class EvaluationSourceWindow(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    journal_collection_id: UUID
    rounds: tuple[JournalArchiveReference, JournalArchiveReference, JournalArchiveReference]

    @model_validator(mode="after")
    def original_sources(self) -> Self:
        non_nil_uuid(self.run_id, "source run")
        non_nil_uuid(self.journal_collection_id, "source journal")
        if len({ref.upload_evidence_id for ref in self.rounds}) != 3:
            raise ValueError("Each source requires three distinct original round archives")
        return self


class EvaluationCaseSlot(FrozenContract):
    round: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId


class EvaluationSupplement(FrozenContract):
    """The approved physical sources and the cases still requiring new native work."""

    sources: tuple[EvaluationSourceWindow, ...] = Field(min_length=1, max_length=179)
    pending: tuple[EvaluationCaseSlot, ...] = Field(min_length=1, max_length=179)

    @model_validator(mode="after")
    def ordered_selection(self) -> Self:
        runs = tuple(source.run_id for source in self.sources)
        slots = tuple((case.round, case.case_id) for case in self.pending)
        if runs != tuple(sorted(set(runs))) or slots != tuple(sorted(set(slots))):
            raise ValueError("Supplement sources and pending cases must be unique and ordered")
        return self


class EvaluationRuntimeBindingPin(FrozenContract):
    """Select one server-defined source profile; no caller-provided source mappings."""

    profile_key: Literal[
        "gridcrew.m3.synthetic.runtime-bindings.s09-publication.v1",
        "gridcrew.m3.synthetic.runtime-bindings.review-claims.v2",
    ]
    checksum: Checksum

    @model_validator(mode="after")
    def fixed_profile(self) -> Self:
        expected = (
            S09_RUNTIME_BINDING_CHECKSUM
            if self.profile_key == S09_RUNTIME_BINDING_PROFILE
            else REVIEW_CLAIM_RUNTIME_BINDING_CHECKSUM
        )
        if self.checksum != expected:
            raise ValueError("evaluation runtime binding profile checksum differs")
        return self


class StartEvaluationRun(FrozenContract):
    release_id: UUID
    candidate_checksum: Checksum
    suite_id: UUID
    suite_version: Annotated[int, Field(strict=True, ge=1)]
    suite_checksum: Checksum
    human_approval: TaskAgentHumanAssignment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    runtime_bindings: EvaluationRuntimeBindingPin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    supplement_sources: tuple[EvaluationSourceWindow, ...] | None = Field(
        default=None, min_length=1, max_length=179, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def identities(self) -> Self:
        non_nil_uuid(self.release_id, "release_id")
        non_nil_uuid(self.suite_id, "suite_id")
        if self.supplement_sources is not None:
            runs = tuple(source.run_id for source in self.supplement_sources)
            if runs != tuple(sorted(set(runs))):
                raise ValueError("Supplement sources must be unique and ordered")
        return self


class CreateEvaluationRunRequest(StartEvaluationRun):
    """Public complete-suite creation requires explicit independent human handling."""

    human_approval: TaskAgentHumanAssignment


class EvaluationCaseInputs(FrozenContract):
    case_id: CaseId
    goal_input: PayloadReference
    sources: tuple[PayloadReference, ...] = Field(default=(), max_length=31)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        refs = (self.goal_input, *self.sources)
        if len({(r.artifact_id, r.artifact_version) for r in refs}) != len(refs):
            raise ValueError("evaluation case requires unique input Artifact versions")
        return self


class RegisterEvaluationCaseInputs(FrozenContract):
    """Explicit registration of the fixed corpus, without caller-provided inputs/answers."""


class EvaluationCaseInputRegistration(FrozenContract):
    dataset_id: UUID
    dataset_version: Annotated[int, Field(strict=True, ge=1)]
    cases: tuple[EvaluationCaseInputs, ...] = Field(min_length=60, max_length=60)

    @model_validator(mode="after")
    def complete_registration(self) -> Self:
        non_nil_uuid(self.dataset_id, "dataset_id")
        if len({c.case_id for c in self.cases}) != 60 or any(c.sources for c in self.cases):
            raise ValueError("registration requires all 60 unique goal inputs only")
        return self


class EvaluationRunSnapshot(FrozenContract):
    schema_version: Literal[1] = 1
    execution_model: Literal["temporal_task_per_case.v1"] = "temporal_task_per_case.v1"
    run_id: UUID
    scope: AssetScopeContract
    employee_id: UUID
    candidate: AssetVersionContract
    dependency_checksum: Checksum
    suite_id: UUID
    suite_version: Annotated[int, Field(strict=True, ge=1)]
    suite_checksum: Checksum
    dataset: DatasetVersionReference
    rules: FrozenEvaluationRules
    configuration_checksum: Checksum
    position_key: PositionKey
    evaluation_context_id: UUID
    execution_principal_id: UUID
    human_approval: TaskAgentHumanAssignment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    runtime_bindings: EvaluationRuntimeBindingPin | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    complete_rounds: Literal[3] = 3
    cases: tuple[EvaluationCaseInputs, ...] = Field(min_length=60, max_length=60)
    journal_opening: EvaluationJournalOpening | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    privacy_opening: EvaluationPrivacyOpening | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    supplement_sources_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    supplement: EvaluationSupplement | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def fixed_configuration(self) -> Self:
        for name in (
            "run_id",
            "employee_id",
            "suite_id",
            "evaluation_context_id",
            "execution_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.candidate.kind != "employee_release"
            or self.candidate.scope.tenant_id != self.scope.tenant_id
            or self.candidate.scope.organization_id not in {None, self.scope.organization_id}
            or self.candidate.scope.workspace_id not in {None, self.scope.workspace_id}
            or len({v.case_id for v in self.cases}) != 60
            or (self.journal_opening is not None and self.journal_opening.run_id != self.run_id)
            or (
                self.privacy_opening is not None
                and (self.privacy_opening.run_id, self.privacy_opening.scope)
                != (self.run_id, self.scope)
            )
            or (
                self.human_approval is not None
                and self.execution_principal_id
                in {
                    self.human_approval.approver_principal_id,
                    self.human_approval.escalation_principal_id,
                }
            )
        ):
            raise ValueError(
                "evaluation run requires one fixed scoped candidate and all unique cases"
            )
        if (self.supplement is None) != (self.supplement_sources_checksum is None) or (
            self.supplement is not None
            and (
                any(source.run_id == self.run_id for source in self.supplement.sources)
                or {slot.case_id for slot in self.supplement.pending}
                - {case.case_id for case in self.cases}
            )
        ):
            raise ValueError(
                "Evaluation supplement differs from the frozen target cases or sources"
            )
        return self


def evaluation_case_task_manifest(
    snapshot: EvaluationRunSnapshot, case: EvaluationCaseInputs, *, require_approval: bool
) -> TaskAgentInputManifest:
    assignment = snapshot.human_approval
    return TaskAgentInputManifest(
        purpose="evaluation",
        employee_id=snapshot.employee_id,
        execution_principal_id=snapshot.execution_principal_id,
        evaluation_context_id=snapshot.evaluation_context_id,
        goal_input=case.goal_input,
        sources=case.sources,
        require_approval=require_approval,
        approver_principal_id=assignment.approver_principal_id if assignment else None,
        escalation_principal_id=assignment.escalation_principal_id if assignment else None,
    )


class EvaluationCaseTaskReference(FrozenContract):
    round: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    input_digest: Checksum

    @model_validator(mode="after")
    def concrete_task(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        return self


class EvaluationRunReceipt(FrozenContract):
    run_id: UUID
    checksum: Checksum
    created_by: UUID
    created_at: AwareDatetime
    # Creation/dispatch intent is not execution, successful evaluation or publication.
    tasks: tuple[EvaluationCaseTaskReference, ...] = Field(min_length=180, max_length=180)

    @model_validator(mode="after")
    def complete_assignment(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.created_by, "created_by")
        if (
            len({t.task_id for t in self.tasks}) != 180
            or len({(t.round, t.case_id) for t in self.tasks}) != 180
        ):
            raise ValueError("evaluation receipt requires 180 distinct actual Task assignments")
        cases = [{t.case_id for t in self.tasks if t.round == r} for r in (1, 2, 3)]
        if len(cases[0]) != 60 or not cases[0] == cases[1] == cases[2]:
            raise ValueError("each of three evaluation rounds must include the same 60 cases")
        return self
