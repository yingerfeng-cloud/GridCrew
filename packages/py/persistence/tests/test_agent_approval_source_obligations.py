"""Pinned synthetic V3/Prompt19/Dataset2 S09 through the actual approval checker.

The immutable values come from a saved synthetic run. Current IAM/native/SQL are
explicit software ports, never proof that the old failed Task was executable.
"""

import json
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject, InvalidMutation
from gridcrew_application.agent_decisions import AgentDecisionChecker, AgentDecisionError
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    synthetic_request_manifest,
)
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_input_exports import case_input_payload_v2
from gridcrew_application.registry import RegistryService, version_from_snapshot
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_contracts.source_observations import SourceObservationRequirements
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_worker_tool.approval_activities import _activity_error
from sqlalchemy.ext.asyncio import AsyncSession


class ActualCase:
    def __init__(self) -> None:
        self.value = json.loads(
            (Path(__file__).parents[4] / "tests/fixtures/m3_approval_source_case.json").read_bytes()
        )
        v = self.value
        self.request = ModelCallRequest.model_validate(v["request"])
        self.release = AssembledReleaseSnapshot.model_validate(v["release"])
        assert (
            payload_checksum(self.release.model_dump(mode="json"))
            == self.request.context.release.checksum
        )
        assert self.release.content.prompt is not None and self.release.content.prompt.version == 19
        versions = [version_from_snapshot(r["snapshot"], r["checksum"]) for r in v["versions"]]
        self.versions = {r.reference: r for r in versions}
        self.policy = RuntimePolicyVersionRecord(
            RuntimePolicySnapshot.model_validate(v["autonomy"]["snapshot"]),
            v["autonomy"]["checksum"],
        )
        self.subject = AuthorizationSubject(
            self.request.context.actor_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.request.context.scope.tenant_id,
            "software:approval-regression",
            "synthetic",
            "synthetic",
        )
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="software",
            run_id="software",
            run_generation=self.request.context.run_generation,
            workflow_type="DigitalEmployeeTaskWorkflow",
            workflow_task_queue="gridcrew.execution.workflow.v1",
            workflow_build_id="gridcrew-m2-file-verifier-v1",
        )
        self.native_calls = 0
        self.sql_calls = 0
        self.sql_denied = False
        self.session = cast(AsyncSession, object())
        contracts = deployed_agent_contracts()
        self.checker = AgentDecisionChecker(
            cast(RegistryService, self),
            cast(RuntimePolicyService, self),
            cast(ArtifactService, self),
            self,
            contracts,
            packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
        )
        self.reader = SqlTaskAgentApprovalSubjects(
            cast(SqlAgentDecisionEvidence, SimpleNamespace(_checker=self.checker)),
            cast(Any, None),
            None,
        )
        case = next(c for c in evaluation_preset().cases if c.case_id == "file_verify-S09")
        binding = EvaluationRequestBinding.model_validate(v["approved_case"]["binding"])
        assert binding.dataset_version == 2
        self.approved = case_input_payload_v2(
            case,
            bound_request=bind_case_request(synthetic_request_manifest(version=3), binding),
            source_bindings=tuple(
                EvaluationRequestSourceBinding.model_validate(s)
                for s in v["approved_case"]["source_bindings"]
            ),
            runtime_bindings=runtime_binding_pin(version=1),
        )
        assert self.approved.content.decode() == v["approved_case"]["content"]
        assert self.approved.checksum == self.request.input_references[0].checksum

    async def approved_case(
        self,
        session: AsyncSession,
        tenant: UUID,
        task: UUID,
        reference: object,
        *,
        historical: bool = False,
    ) -> object:
        self.sql_calls += 1
        assert session is self.session and not historical
        assert (tenant, task, reference) == (
            self.request.context.scope.tenant_id,
            self.request.context.owner_id,
            self.request.input_references[0],
        )
        return None if self.sql_denied else self.approved

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        assert (binding, request) == (self.binding, self.request)
        self.native_calls += 1

    async def read_graph(self, _subject: object, *, roots: Any, manifest: Any) -> Any:
        result = {}
        pending = list(roots)
        while pending:
            ref = pending.pop()
            if ref in result:
                continue
            version = self.versions[ref]
            node = manifest[ref]
            assert version.descriptor() == node.descriptor
            assert version.definition.dependencies == node.dependencies
            result[ref] = (
                SimpleNamespace(status=self.value["parent_statuses"][str(ref.object_id)]),
                version,
            )
            pending.extend(d.reference for d in version.definition.dependencies)
        return result

    async def get_version(
        self, _subject: object, kind: AssetKind, oid: UUID, version: int
    ) -> RuntimePolicyVersionRecord:
        assert (kind, oid, version) == (
            AssetKind.AUTONOMY_POLICY,
            self.policy.snapshot.object_id,
            self.policy.snapshot.version,
        )
        return self.policy

    async def get_artifact(self, _subject: object, oid: UUID) -> object:
        a = self.value["source"]["artifact"]
        assert str(oid) == a["id"]
        return SimpleNamespace(
            **{k: UUID(a[k]) for k in ("tenant_id", "organization_id", "workspace_id")},
            status=a["status"],
        )

    async def list_versions(self, _subject: object, oid: UUID) -> object:
        a = self.value["source"]
        assert str(oid) == a["artifact"]["id"]
        return (SimpleNamespace(**a["version"]),)

    async def download(self, _subject: object, oid: UUID, version: int) -> ArtifactDownload:
        a = self.value["source"]
        v = a["version"]
        assert (str(oid), version) == (a["artifact"]["id"], v["version"])
        return ArtifactDownload(
            "file.records.json",
            v["media_type"],
            v["checksum"],
            v["size_bytes"],
            a["content"].encode(),
        )


async def test_actual_case_reproduces_unbound_without_native_impersonation() -> None:
    f = ActualCase()
    with pytest.raises(AgentDecisionError, match=r"agent\.request_observations_unbound") as caught:
        await f.checker._check_sources(
            subject=f.subject,
            request=f.request,
            release=f.release,
            response=f.value["candidate_raw"].encode(),
            historical=False,
        )
    assert f.native_calls == 0
    failure = _activity_error(caught.value, phase="begin")
    assert failure.type == "GridCrewInvalidTaskFact" and failure.non_retryable
    assert failure.details == (
        {
            "profile": "gridcrew.approval.failure.v1",
            "phase": "begin",
            "stage": "approval.plan_sources",
            "reason_code": "agent.request_observations_unbound",
        },
    )


async def test_approval_rechecks_actual_bound_obligations_and_preserves_all_s09_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ActualCase()
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request",
        f.approved_case,
    )
    checked = await f.reader._check_decision(
        f.session, f.subject, f.binding, f.request, f.release, f.value["candidate_raw"].encode(), f
    )
    assert f.sql_calls == 1 and f.native_calls == 2
    assert checked.requirements == SourceObservationRequirements.model_validate(
        f.value["expected_requirements"]
    )
    assert (
        checked.proposal.disposition == "request_approval" and checked.planned_tool_operations == 4
    )
    assert {
        s.proposal.step_key: payload_checksum(
            checked.materialize(s.proposal.step_key, {}).model_dump(mode="json")
        )
        for s in checked.steps
    } == f.value["expected_parameter_hashes"]


async def test_lost_dataset_goal_binding_cannot_be_replaced_with_an_empty_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = ActualCase()
    f.sql_denied = True
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_request_inputs.approved_evaluation_request",
        f.approved_case,
    )
    with pytest.raises(InvalidMutation, match="actual Dataset request"):
        await f.reader._check_decision(
            f.session,
            f.subject,
            f.binding,
            f.request,
            f.release,
            f.value["candidate_raw"].encode(),
            f,
        )
    assert f.sql_calls == 1 and f.native_calls == 0
