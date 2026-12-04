"""Resolve public action names only on their original, completed capability steps."""

from dataclasses import dataclass
from uuid import UUID

from gridcrew_contracts.delivery_review import DELIVERY_REVIEW_SKILL_BINDING
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_deliveries import (
    EvaluationCaseDeliverySources,
    ObservedDeliveryResult,
)
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3
from gridcrew_contracts.platform_skills import (
    CITATION_SKILL_BINDING,
    FILE_SKILL_BINDING,
    FileInspectionInput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.delivery_review import review_delivery
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.platform_skills import cite_document, verify_file
from gridcrew_application.position_blueprints import PUBLISH

_PUBLIC_ACTIONS = {
    # Both the handler name and the operation in the published .<operation>.skill.vN
    # binding identify the action. Neither name is derived from the model's text.
    kind: frozenset((handler, binding.rsplit(".", 3)[1]))
    for kind, handler, binding in (
        ("file_verification", verify_file.__name__, FILE_SKILL_BINDING),
        ("file_verification_v2", verify_file.__name__, FILE_SKILL_BINDING_V2),
        ("file_verification_v3", verify_file.__name__, FILE_SKILL_BINDING_V3),
        ("document_citation", cite_document.__name__, CITATION_SKILL_BINDING),
        ("document_facts", extract_document_facts.__name__, DOCUMENT_FACT_SKILL_BINDING),
        ("delivery_review", review_delivery.__name__, DELIVERY_REVIEW_SKILL_BINDING),
    )
}

type StepPath = tuple[str | int, ...]


def checked_human_plan_paths(
    value: object, decisions: EvaluationCaseDecisionSources
) -> frozenset[StepPath]:
    if not isinstance(value, (TaskAgentPlan, TaskPublicationPreviewRequest)):
        return frozenset()
    ref = (
        value.decision
        if isinstance(value, TaskAgentPlan)
        else value.opening.decision.cognition.decision
    )
    sources = [
        d
        for d in decisions.decisions
        if d.reference == ref
        and d.agrees_with_recorded
        and d.recheck_result == "checked_candidate"
        and d.disposition in {"request_input", "request_approval"}
    ]
    if len(sources) != 1:
        return frozenset()
    source = sources[0]
    action = PUBLISH.rsplit(".", 3)[1]
    if isinstance(value, TaskPublicationPreviewRequest):
        req = value.requirement
        if source.disposition == "request_approval" and (req.binding_id, req.step_key) == (
            PUBLISH,
            action,
        ):
            return frozenset({("requirement", "binding_id"), ("requirement", "step_key")})
        return frozenset()
    if value.disposition != source.disposition:
        return frozenset()
    paths: set[StepPath] = set()
    approved_publications = set()
    for index, req in enumerate(value.preview_requirements or ()):
        if (req.binding_id, req.step_key) == (PUBLISH, action):
            approved_publications.add(req.capability)
            paths.update(
                {
                    ("preview_requirements", index, "step_key"),
                    ("preview_requirements", index, "binding_id"),
                }
            )
    names: set[str] = set()
    for i, step in enumerate(value.steps):
        if (
            step.capability == source.selected_skill
            and step.step_key in _PUBLIC_ACTIONS["file_verification"]
        ) or (step.capability in approved_publications and step.step_key == action):
            paths.add(("steps", i, "step_key"))
            paths.update(
                ("steps", i, "depends_on", j)
                for j, dependency in enumerate(step.depends_on)
                if dependency in names
            )
            names.add(step.step_key)
    if value.input_requirements == source.input_requirements:
        for i, requirement in enumerate(value.input_requirements or ()):
            if (
                requirement.capability == source.selected_skill
                and requirement.step_key in names
                and requirement.parameter in FileInspectionInput.model_fields
            ):
                paths.update(
                    {("input_requirements", i, "step_key"), ("input_requirements", i, "parameter")}
                )
    return frozenset(paths)


@dataclass(frozen=True)
class VerifiedStepNames:
    steps: frozenset[tuple[UUID, TaskAgentStep]]
    receipts: frozenset[TaskAgentReceipt]
    source_checksum: str

    def paths(self, value: object) -> frozenset[StepPath]:
        if isinstance(value, TaskAgentDeliveryRequest):
            return frozenset(("plan", *path) for path in self.paths(value.plan)) | frozenset(
                ("receipts", i, "step_key")
                for i, receipt in enumerate(value.receipts)
                if receipt in self.receipts
            )
        if isinstance(value, TaskAgentPlan):
            return frozenset(
                ("steps", i, "step_key")
                for i, step in enumerate(value.steps)
                if (value.decision.evidence_id, step) in self.steps
            )
        if isinstance(value, TaskAgentStepRequest):
            decision = value.decision.cognition.decision
            if decision is not None and (decision.evidence_id, value.step) in self.steps:
                return frozenset({("step", "step_key")})
        if isinstance(value, TaskAgentReceipt) and value in self.receipts:
            return frozenset({("step_key",)})
        return frozenset()


def _matches_public_action(
    request: TaskAgentStepRequest, result: ObservedDeliveryResult | None
) -> bool:
    if result is None:
        return False
    names = _PUBLIC_ACTIONS.get(result.kind, frozenset())
    key = request.step.step_key
    if key in names:
        return True
    # Input 0 is the goal. The request's zero-based source ordinal is independent
    # of model step names, Activity scheduling order and sorted delivery results.
    inputs = request.decision.inputs.input_references
    file = result.inspected_file
    if file is None or len(inputs) < 3 or file == inputs[0] or inputs.count(file) != 1:
        return False
    index = inputs.index(file) - 1
    return any(key == f"{name}_{index}" for name in names)


def verified_step_names(
    capabilities: EvaluationCaseCapabilitySources, delivery: EvaluationCaseDeliverySources
) -> VerifiedStepNames:
    # SQL reconstructs each original receipt from its own registration, result and Evidence.
    # Delivery independently downloads the referenced output and validates its typed content.
    outputs = {(v.result_id, v.output): v for v in delivery.result_sources}
    steps, receipts = set(), set()
    for activity in capabilities.native_activities:
        request, receipt = activity.original_request, activity.original_result
        if not (
            activity.kind == "step"
            and activity.state == "completed"
            and activity.registration_ids
            and isinstance(request, TaskAgentStepRequest)
            and isinstance(receipt, TaskAgentReceipt)
            and request.decision.task_id == delivery.task_id
            and request.decision.cognition.decision is not None
            and request.step.capability == receipt.capability
            and request.step.step_key == receipt.step_key
            and _matches_public_action(request, outputs.get((receipt.execution_id, receipt.output)))
        ):
            continue
        steps.add((request.decision.cognition.decision.evidence_id, request.step))
        receipts.add(receipt)
    return VerifiedStepNames(
        frozenset(steps),
        frozenset(receipts),
        payload_checksum(
            {
                "capability": capabilities.sql_source_checksum,
                "delivery": payload_checksum(delivery.model_dump(mode="json")),
            }
        ),
    )
