"""Candidate/suite preparation with explicit ports, not real execution or native SQL proof."""

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    PlatformService,
    WorkspaceRecord,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_candidate_plans import (
    CandidateEvaluationInspection,
    CandidateEvaluationInspector,
    CandidateEvaluationPlanService,
)
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.execution import EmployeeReleaseRecord, QualifiedReleaseRecord
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateHistoryView,
    ReleaseDependencyManifest,
    assembly_bytes,
)
from gridcrew_contracts.evaluation_candidate_plans import PreviewCandidateEvaluation
from gridcrew_contracts.evaluation_suites import (
    DatasetVersionReference,
    EvaluationSuiteDefinition,
    EvaluationSuiteSnapshot,
    EvaluationSuiteVersionView,
    EvaluationSuiteView,
)
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.release_use import ReleaseQualificationFacts

from tests.fixtures.m3_assembly_snapshot import snapshot
from tests.fixtures.m3_candidate_history import history


class Fixture:
    def __init__(self) -> None:
        body = snapshot()
        environment = {
            "kind": "connector_environment",
            "object_id": str(UUID(int=50)),
            "scope": body["scope"],
            "version": 1,
            "schema_version": 1,
            "checksum": "c" * 64,
        }
        body["content"]["environments"] = [environment]
        body["dependency_manifest"]["nodes"].append(
            {"descriptor": {"reference": environment}, "dependencies": []}
        )
        body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
            body["dependency_manifest"]
        ).model_dump(mode="json")
        body["dependency_checksum"] = hashlib.sha256(
            assembly_bytes(body["dependency_manifest"])
        ).hexdigest()
        parsed = AssembledReleaseSnapshot.model_validate(body)
        self.history = history().model_copy(
            update={
                "receipt": history().receipt.model_copy(
                    update={
                        "snapshot": parsed,
                        "checksum": hashlib.sha256(
                            assembly_bytes(parsed.model_dump(mode="json"))
                        ).hexdigest(),
                    }
                )
            }
        )
        candidate = self.history.receipt
        assert parsed.content.model_policy and parsed.content.autonomy_policy
        self.workspace = WorkspaceRecord(
            candidate.evaluation_workspace_id,
            UUID(int=1),
            UUID(int=2),
            "evaluation",
            "Evaluation",
            "active",
            1,
        )
        definition = EvaluationSuiteDefinition(
            dataset=DatasetVersionReference(dataset_id=uuid4(), version=1, checksum="a" * 64),
            candidate_position_key="source_cite",
            model_policy=parsed.content.model_policy,
            autonomy_policy=parsed.content.autonomy_policy,
            environments=parsed.content.environments,
        )
        suite = EvaluationSuiteSnapshot(
            suite_id=uuid4(),
            tenant_id=UUID(int=1),
            organization_id=UUID(int=2),
            workspace_id=candidate.evaluation_workspace_id,
            version=1,
            definition=definition,
            model_settings=ModelPolicyDefinition(name="Model"),
            autonomy_settings=AutonomyPolicyDefinition(name="Autonomy"),
            rules=evaluation_rules(),
        )
        self.suite = EvaluationSuiteVersionView(
            suite=EvaluationSuiteView(
                id=suite.suite_id,
                tenant_id=suite.tenant_id,
                organization_id=suite.organization_id,
                workspace_id=suite.workspace_id,
                owner_principal_id=UUID(int=6),
                business_key="fixture.suite",
                name="Suite",
                current_version=1,
                status="active",
            ),
            snapshot=suite,
            checksum=payload_checksum(suite.model_dump(mode="json")),
            created_by=UUID(int=6),
            created_at=datetime.now(UTC),
        )
        record = EmployeeReleaseRecord(
            id=candidate.release_id,
            tenant_id=UUID(int=1),
            employee_id=parsed.employee_id,
            organization_id=UUID(int=2),
            owner_principal_id=UUID(int=6),
            release_version=2,
            workflow_type=parsed.workflow.type,
            workflow_build_id=parsed.workflow.build_id,
            workflow_contract_version=parsed.workflow.contract_version,
            input_schema=parsed.input_schema,
            output_schema=parsed.output_schema,
            policy_references=parsed.policy_references,
            dependency_manifest=parsed.dependency_manifest.model_dump(),
            checksum=candidate.checksum,
            source_kind="assembly",
            status="executable",
        )
        facts = ReleaseQualificationFacts(
            AssetScope(UUID(int=1), UUID(int=2)),
            candidate.release_id,
            parsed.employee_id,
            candidate.checksum,
            "assembly",
            "executable",
            False,
            candidate.evaluation_context_id,
            candidate.evaluation_principal_id,
            candidate.evaluation_workspace_id,
            None,
        )
        self.inspection = CandidateEvaluationInspection(
            QualifiedReleaseRecord(record, facts, parsed),
            template_blueprint(platform_position_templates()[0]),
        )
        self.denied: str | None = None
        self.inspections = 0
        self.subject = AuthorizationSubject(
            UUID(int=6),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            UUID(int=1),
            "software",
            "software",
            "a" * 32,
        )
        self.request = PreviewCandidateEvaluation(
            candidate_checksum=candidate.checksum,
            suite_id=suite.suite_id,
            suite_version=1,
            suite_checksum=self.suite.checksum,
        )
        self.service = CandidateEvaluationPlanService(
            cast(AssemblyDraftService, SimpleNamespace(get_candidate_history=self.candidate)),
            cast(EvaluationSuiteService, SimpleNamespace(get_version=self.suite_version)),
            cast(PlatformService, SimpleNamespace(get_workspace=self.read_workspace)),
            cast(CandidateEvaluationInspector, self),
            environment="test",
            current_rules=evaluation_rules,
        )

    async def candidate(self, *_: object) -> AssemblyCandidateHistoryView:
        if self.denied == "candidate":
            raise AuthorizationDenied("Current candidate permission denied")
        return self.history

    async def suite_version(self, *_: object) -> EvaluationSuiteVersionView:
        if self.denied == "suite":
            raise AuthorizationDenied("Current source permission denied")
        return self.suite

    async def read_workspace(self, *_: object) -> WorkspaceRecord:
        if self.denied == "workspace":
            raise AuthorizationDenied("Current isolated workspace permission denied")
        return self.workspace

    async def inspect(self, *_: object) -> CandidateEvaluationInspection:
        self.inspections += 1
        return self.inspection
