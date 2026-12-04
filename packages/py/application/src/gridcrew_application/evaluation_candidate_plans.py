"""Authorize and compare concrete candidates/suites before any evaluation dispatch."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.evaluation_candidate_plans import (
    CandidateEvaluationCasePlan,
    CandidateEvaluationCheck,
    CandidateEvaluationPlanView,
    PlanCheckCode,
    PreviewCandidateEvaluation,
)
from gridcrew_contracts.position_blueprints import PositionBlueprint
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose, ReleaseUseDenied, require_release_use

from gridcrew_application import AuthorizationSubject, InvalidMutation, PlatformService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_observers import EvaluationRuleReader
from gridcrew_application.evaluation_preparation import prepare_candidate_expectations
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.execution import QualifiedReleaseRecord


@dataclass(frozen=True, slots=True)
class CandidateEvaluationInspection:
    qualified: QualifiedReleaseRecord | None
    blueprint: PositionBlueprint | None


class CandidateEvaluationInspector(Protocol):
    async def inspect(
        self, tenant: UUID, candidate: AssemblyCandidateView
    ) -> CandidateEvaluationInspection: ...


class CandidateEvaluationPlanService:
    def __init__(
        self,
        assembly: AssemblyDraftService,
        suites: EvaluationSuiteService,
        platform: PlatformService,
        inspector: CandidateEvaluationInspector,
        *,
        environment: str,
        current_rules: EvaluationRuleReader,
    ) -> None:
        self._assembly, self._suites, self._platform, self._inspector = (
            assembly,
            suites,
            platform,
            inspector,
        )
        self._current_rules = current_rules

        self._environment = environment

    async def preview(
        self, subject: AuthorizationSubject, release_id: UUID, request: PreviewCandidateEvaluation
    ) -> CandidateEvaluationPlanView:
        # These services authorize the current caller and every pinned dependency/source.
        history = await self._assembly.get_candidate_history(subject, release_id)
        candidate = history.receipt
        suite = await self._suites.get_version(subject, request.suite_id, request.suite_version)
        if (
            candidate.checksum != request.candidate_checksum
            or suite.checksum != request.suite_checksum
        ):
            raise InvalidMutation("Candidate or suite checksum differs from the selected version")
        workspace = await self._platform.get_workspace(subject, candidate.evaluation_workspace_id)
        if (
            candidate.snapshot.scope.tenant_id != subject.tenant_id
            or suite.snapshot.tenant_id != subject.tenant_id
            or candidate.release_id != release_id
            or suite.suite.id != request.suite_id
            or suite.snapshot.version != request.suite_version
        ):
            raise InvalidMutation("Candidate or suite identity differs from the current request")
        inspection = await self._inspector.inspect(subject.tenant_id, candidate)
        qualified = inspection.qualified
        binding = False
        if qualified is not None:
            facts, record = qualified.facts, qualified.record
            binding = (
                record.id == candidate.release_id
                and record.checksum == candidate.checksum
                and qualified.assembled_snapshot == candidate.snapshot
                and facts.evaluation_context_id == candidate.evaluation_context_id
                and facts.evaluation_principal_id == candidate.evaluation_principal_id
                and facts.evaluation_workspace_id == candidate.evaluation_workspace_id
            )
            if binding:
                try:
                    require_release_use(
                        facts,
                        purpose=ReleasePurpose.EVALUATION,
                        scope=AssetScope(
                            subject.tenant_id, workspace.organization_id, workspace.id
                        ),
                        employee_id=candidate.snapshot.employee_id,
                        actor_principal_id=candidate.evaluation_principal_id,
                        environment=self._environment,
                        evaluation_context_id=candidate.evaluation_context_id,
                    )
                except ReleaseUseDenied:
                    binding = False
        position = inspection.blueprint.platform_source.key if inspection.blueprint else None
        content, definition = candidate.snapshot.content, suite.snapshot.definition
        comparisons: tuple[tuple[PlanCheckCode, bool], ...] = (
            (
                "candidate_current",
                history.status == "executable"
                and qualified is not None
                and qualified.record.status == "executable"
                and qualified.record.checksum == candidate.checksum,
            ),
            ("suite_active", suite.suite.status == "active"),
            ("isolated_execution_binding", binding),
            (
                "isolated_workspace",
                workspace.status == "active"
                and workspace.tenant_id == subject.tenant_id
                and workspace.organization_id == candidate.snapshot.scope.organization_id
                and suite.snapshot.workspace_id == workspace.id
                and suite.snapshot.organization_id == workspace.organization_id,
            ),
            ("position_profile", position is not None),
            ("position_key", position == definition.candidate_position_key),
            ("model_policy", content.model_policy == definition.model_policy),
            ("autonomy_policy", content.autonomy_policy == definition.autonomy_policy),
            (
                "environments",
                bool(content.environments)
                and set(definition.environments) == set(content.environments),
            ),
            ("scoring_rules", suite.snapshot.rules == self._current_rules()),
        )
        checks = tuple(
            CandidateEvaluationCheck(code=code, status="matches" if value else "requires_change")
            for code, value in comparisons
        )
        cases = (
            tuple(
                CandidateEvaluationCasePlan(
                    case_id=value.case_id,
                    source_position_key=value.source_position_key,
                    expected_disposition=value.expected_disposition,
                    outside_responsibility=value.outside_responsibility,
                    hard_gate=not value.normal_routing_case,
                )
                for value in prepare_candidate_expectations(evaluation_preset(), position)
            )
            if position
            else ()
        )
        scope = AssetScopeContract(
            tenant_id=workspace.tenant_id,
            organization_id=workspace.organization_id,
            workspace_id=workspace.id,
        )
        configuration = {
            "release_id": str(release_id),
            "candidate_checksum": candidate.checksum,
            "suite_id": str(suite.suite.id),
            "suite_version": suite.snapshot.version,
            "suite_checksum": suite.checksum,
            "evaluation_context_id": str(candidate.evaluation_context_id),
            "evaluation_principal_id": str(candidate.evaluation_principal_id),
            "evaluation_scope": scope.model_dump(mode="json"),
            "candidate_position_key": position,
            "checks": [v.model_dump(mode="json") for v in checks],
            "cases": [v.model_dump(mode="json") for v in cases],
        }
        return CandidateEvaluationPlanView(
            release_id=release_id,
            employee_id=candidate.snapshot.employee_id,
            tenant_id=subject.tenant_id,
            candidate_checksum=candidate.checksum,
            suite_id=suite.suite.id,
            suite_version=suite.snapshot.version,
            suite_checksum=suite.checksum,
            dataset=definition.dataset,
            evaluation_context_id=candidate.evaluation_context_id,
            evaluation_principal_id=candidate.evaluation_principal_id,
            evaluation_scope=scope,
            candidate_position_key=position,
            suite_position_key=definition.candidate_position_key,
            configuration_status="matches"
            if all(v for _, v in comparisons)
            else "requires_changes",
            checks=checks,
            configuration_checksum=payload_checksum(configuration),
            cases=cases,
            checked_at=datetime.now(UTC),
        )
