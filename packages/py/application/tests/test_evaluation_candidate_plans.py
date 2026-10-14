"""Candidate/suite preparation with explicit ports, not real execution or native SQL proof."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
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
from pydantic import ValidationError
from test_m3_candidate_history import history

from tests.fixtures.m3_assembly_snapshot import snapshot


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


async def test_configuration_match_keeps_sixty_cases_unrun_and_no_execution_qualification() -> None:
    f = Fixture()
    first = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    second = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert first.configuration_status == "matches"
    assert first.configuration_checksum == second.configuration_checksum
    assert len(first.cases) == 60 and sum(v.outside_responsibility for v in first.cases) == 40
    assert sum(not v.hard_gate for v in first.cases) == 10
    assert all(v.expected_disposition == "refuse" for v in first.cases if v.outside_responsibility)
    assert first.execution_status == "not_started" and first.evaluation_service == "not_ready"
    assert first.publication_qualification == "not_granted"


@pytest.mark.parametrize("denied", ["candidate", "suite", "workspace"])
async def test_current_read_denial_prevents_inspection_and_case_plan_disclosure(
    denied: str,
) -> None:
    f = Fixture()
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert f.inspections == 0


@pytest.mark.parametrize("field", ["candidate_checksum", "suite_checksum"])
async def test_stale_selected_checksum_is_rejected_before_inspection(field: str) -> None:
    f = Fixture()
    with pytest.raises(InvalidMutation):
        await f.service.preview(
            f.subject, f.history.receipt.release_id, f.request.model_copy(update={field: "f" * 64})
        )
    assert f.inspections == 0


@pytest.mark.parametrize(
    "change,check",
    [
        ("position", "position_key"),
        ("workspace", "isolated_workspace"),
        ("model", "model_policy"),
        ("autonomy", "autonomy_policy"),
        ("environments", "environments"),
        ("rules", "scoring_rules"),
        ("suite_disabled", "suite_active"),
        ("revoked", "candidate_current"),
        ("principal", "isolated_execution_binding"),
    ],
)
async def test_incompatible_configuration_is_reported_without_starting(
    change: str, check: str
) -> None:
    f = Fixture()
    suite = f.suite.snapshot
    if change in {"model", "autonomy"}:
        key = change + "_policy"
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(
                            update={
                                key: getattr(suite.definition, key).model_copy(
                                    update={"version": 2}
                                )
                            }
                        )
                    }
                )
            }
        )
    elif change == "position":
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(
                            update={"candidate_position_key": "file_verify"}
                        )
                    }
                )
            }
        )
    elif change == "workspace":
        f.suite = f.suite.model_copy(
            update={"snapshot": suite.model_copy(update={"workspace_id": uuid4()})}
        )
    elif change == "environments":
        ref = suite.definition.environments[0].model_copy(update={"version": 2})
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(update={"environments": (ref,)})
                    }
                )
            }
        )
    elif change == "rules":
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "rules": suite.rules.model_copy(update={"scoring_code_checksum": "f" * 64})
                    }
                )
            }
        )
    elif change == "suite_disabled":
        f.suite = f.suite.model_copy(
            update={"suite": f.suite.suite.model_copy(update={"status": "disabled"})}
        )
    elif change == "revoked":
        f.history = f.history.model_copy(
            update={"status": "revoked", "revoked_at": datetime.now(UTC)}
        )
        f.inspection = replace(f.inspection, qualified=None)
    else:
        assert f.inspection.qualified
        q = f.inspection.qualified
        f.inspection = replace(
            f.inspection,
            qualified=replace(q, facts=replace(q.facts, evaluation_principal_id=uuid4())),
        )
    result = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert result.configuration_status == "requires_changes"
    assert next(v for v in result.checks if v.code == check).status == "requires_change"
    assert result.execution_status == "not_started"


def test_preview_cannot_accept_passed_configuration_or_execution_claims() -> None:
    f = Fixture()
    for field in ("passed", "configuration_status", "evaluation_principal_id", "execution_status"):
        with pytest.raises(ValidationError):
            PreviewCandidateEvaluation.model_validate({**f.request.model_dump(), field: True})


async def test_unsupported_historical_position_has_no_invented_plan() -> None:
    f = Fixture()
    f.inspection = replace(f.inspection, blueprint=None)
    value = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert value.configuration_status == "requires_changes" and value.cases == ()
    assert value.candidate_position_key is None


async def test_response_contract_rejects_incomplete_cases_or_inconsistent_check_summary() -> None:
    from gridcrew_contracts.evaluation_candidate_plans import CandidateEvaluationPlanView

    f = Fixture()
    value = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    document = value.model_dump(mode="json")
    for change in (
        {"cases": document["cases"][:-1]},
        {"configuration_status": "requires_changes"},
        {"checks": [document["checks"][0]] * 10},
    ):
        with pytest.raises(ValidationError):
            CandidateEvaluationPlanView.model_validate({**document, **change})
