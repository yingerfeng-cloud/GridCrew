"""Dispatch exact deployed capability bindings through their governed executors."""

from gridcrew_application import InvalidMutation
from gridcrew_contracts.delivery_review import DELIVERY_REVIEW_SKILL_BINDING
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING
from gridcrew_contracts.document_publications import PUBLICATION_TOOL_BINDING
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2
from gridcrew_contracts.file_inspection_v3 import (
    FILE_SKILL_BINDING_V3,
    FILE_TOOL_BINDING_V3,
)
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.file_tool_results import SqlFileToolResults
from gridcrew_persistence.file_tool_results_v2 import SqlFileToolResultsV2
from gridcrew_persistence.file_tool_results_v3 import SqlFileToolResultsV3
from gridcrew_tool_gateway.file_inspection_v2 import TaskFileInspectionGatewayV2
from gridcrew_tool_gateway.file_inspection_v3 import TaskFileInspectionGatewayV3
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    TaskFileInspectionGateway,
)
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway

from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from gridcrew_worker_tool.delivery_review_execution import TaskDeliveryReviewSkillExecutor
from gridcrew_worker_tool.document_fact_skill_execution import TaskDocumentFactSkillExecutor
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from gridcrew_worker_tool.file_skill_execution_v2 import TaskFileSkillExecutorV2
from gridcrew_worker_tool.file_skill_execution_v3 import TaskFileSkillExecutorV3
from gridcrew_worker_tool.publication_execution import TaskPublicationExecutor


class TaskCapabilityExecutor:
    def __init__(
        self,
        checks: SqlCapabilityCallChecks,
        file_gateway: TaskFileInspectionGateway,
        file_results: SqlFileToolResults,
        document_gateway: TaskDocumentReadGateway,
        document_results: SqlDocumentToolResults,
        file_skill: TaskFileSkillExecutor,
        citation_skill: TaskCitationSkillExecutor,
        publication: TaskPublicationExecutor | None = None,
        document_fact_skill: TaskDocumentFactSkillExecutor | None = None,
        file_gateway_v2: TaskFileInspectionGatewayV2 | None = None,
        file_results_v2: SqlFileToolResultsV2 | None = None,
        file_skill_v2: TaskFileSkillExecutorV2 | None = None,
        file_gateway_v3: TaskFileInspectionGatewayV3 | None = None,
        file_results_v3: SqlFileToolResultsV3 | None = None,
        file_skill_v3: TaskFileSkillExecutorV3 | None = None,
        delivery_review_skill: TaskDeliveryReviewSkillExecutor | None = None,
    ) -> None:
        self._checks = checks
        self._file_gateway, self._file_results = file_gateway, file_results
        self._document_gateway, self._document_results = document_gateway, document_results
        self._file_skill, self._citation_skill = file_skill, citation_skill
        self._publication = publication
        self._document_fact_skill = document_fact_skill
        self._file_gateway_v2 = file_gateway_v2
        self._file_results_v2 = file_results_v2
        self._file_skill_v2 = file_skill_v2
        self._file_gateway_v3 = file_gateway_v3
        self._file_results_v3 = file_results_v3
        self._file_skill_v3 = file_skill_v3
        self._delivery_review_skill = delivery_review_skill

    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        if (
            self._publication is not None
            and request.approval is not None
            and request.step.capability.kind == "tool"
        ):
            source = await self._checks._registrations._source.read(request)
            if source.step.contract.binding.binding_id == PUBLICATION_TOOL_BINDING:
                return await self._publication.execute(request)
        # Routing is a scoped metadata read. Every selected Gateway/Skill entry
        # retains its complete source, parameter, native and permission checks.
        binding = await self._checks.select_binding(request)
        key = (binding.kind, binding.binding_id)
        if (
            key == (AssetKind.SKILL, DELIVERY_REVIEW_SKILL_BINDING)
            and self._delivery_review_skill is not None
        ):
            return await self._delivery_review_skill.execute(request)
        if key == (AssetKind.TOOL, FILE_TOOL_BINDING):
            return await self._file_gateway.execute_and_publish(request, self._file_results)
        if (
            key == (AssetKind.TOOL, FILE_TOOL_BINDING_V2)
            and self._file_gateway_v2 is not None
            and self._file_results_v2 is not None
        ):
            return await self._file_gateway_v2.execute_and_publish(request, self._file_results_v2)
        if (
            key == (AssetKind.TOOL, FILE_TOOL_BINDING_V3)
            and self._file_gateway_v3 is not None
            and self._file_results_v3 is not None
        ):
            return await self._file_gateway_v3.execute_and_publish(request, self._file_results_v3)
        if key == (AssetKind.TOOL, DOCUMENT_TOOL_BINDING):
            return await self._document_gateway.execute_and_publish(request, self._document_results)
        if key == (AssetKind.SKILL, FILE_SKILL_BINDING):
            return await self._file_skill.execute(request)
        if key == (AssetKind.SKILL, FILE_SKILL_BINDING_V2) and self._file_skill_v2 is not None:
            return await self._file_skill_v2.execute(request)
        if key == (AssetKind.SKILL, FILE_SKILL_BINDING_V3) and self._file_skill_v3 is not None:
            return await self._file_skill_v3.execute(request)
        if key == (AssetKind.SKILL, CITATION_SKILL_BINDING):
            return await self._citation_skill.execute(request)
        if (
            key == (AssetKind.SKILL, DOCUMENT_FACT_SKILL_BINDING)
            and self._document_fact_skill is not None
        ):
            return await self._document_fact_skill.execute(request)
        raise InvalidMutation("Task has no deployed read-only executor for this exact binding")
