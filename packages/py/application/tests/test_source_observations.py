"""Real typed plan/fact algorithms; SQL, native, IAM and document I/O are explicit ports."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from importlib.resources import files
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import acceptance_semantic_catalog_checksum
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    AgentDecisionError,
    CheckedAgentDecision,
    CheckedAgentStep,
    decision_identity,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.document_facts import extract_document_facts
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import ApprovedModelPayload
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_observations import (
    ObservationCoverageError,
    observation_release,
    require_delivered_observations,
    require_planned_observations,
    required_source_observations,
)
from gridcrew_application.task_delivery import TaskAgentDeliveryAssembler, TaskDeliveryContent
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_facts import DocumentFactsInput, DocumentFactsOutput
from gridcrew_contracts.file_inspection_v2 import FILE_TOOL_BINDING_V2, FileVerificationOutputV2
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_contracts.source_observations import SourceObservationRequirements
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStep,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_document_decision import citation_graph
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def prepared(
    *, facts: bool = False, version: int = 15
) -> tuple[DecisionFixture, ApprovedModelPayload]:
    f, approved = bound_fixture(version=version)
    # The shared fixture originally exercises messages, not Registry read authority.
    skill = f.records[f.skill.object_id]
    tool = next(
        record
        for record in f.records.values()
        if record.definition.binding is not None
        and record.definition.binding.binding_id == FILE_TOOL_BINDING_V2
    )
    f.records[f.skill.object_id] = f.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    f.contracts = deployed_agent_contracts()
    if facts:
        wanted = required_source_observations(approved, f.m.request).items[0]
        citation_graph(f, document=wanted.document, fact_locators=wanted.locators)
        f.rebind()
    else:
        f.decision["selected_skill"] = f.skill.model_dump(mode="json")
        f.decision["plan"] = [f.step("verify")]
    f.decision.update(
        identity=decision_identity(f.m.request).model_dump(mode="json"),
        position_reference=f.m.release.content.position.model_dump(mode="json"),
        semantics={
            "catalog_checksum": acceptance_semantic_catalog_checksum(version=3),
            "logical_skill_key": "file_verify",
            "missing_input_keys": [],
        },
    )
    f.checker = AgentDecisionChecker(
        cast(RegistryService, f.registry),
        cast(RuntimePolicyService, f.policies),
        cast(ArtifactService, f.artifacts),
        f,
        f.contracts,
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )
    return f, approved


async def check(
    f: DecisionFixture, wanted: SourceObservationRequirements | None
) -> CheckedAgentDecision:
    return await f.checker.check(
        subject=f.subject,
        binding=f.binding,
        request=f.m.request,
        release=f.m.release,
        response=json.dumps(f.decision, ensure_ascii=False).encode(),
        requirements=wanted,
    )


def test_requests_are_only_registered_locations_not_available_paths_or_expected_values() -> None:
    f, approved = prepared()
    expected = required_source_observations(approved, f.m.request)
    assert len(expected.items) == 1
    item = expected.items[0]
    assert item.artifact == f.m.references[1]
    assert item.document.expected_checksum == item.artifact.checksum
    assert {"records.0.name", "records.1.value", "$record_count", "record_count"} <= set(
        item.locators
    )
    body = expected.model_dump_json()
    assert "甲" not in body and "乙" not in body
    assert "case_id" not in body and "expected_facts" not in body and "value_json" not in body
    assert not hasattr(item, "value_json")


@pytest.mark.parametrize(
    "fault", ["artifact", "version", "checksum", "logical_source", "manifest", "raw"]
)
def test_requirements_reject_substituted_source_or_original_bytes(fault: str) -> None:
    f, approved = prepared()
    bindings = list(approved.source_bindings)
    if fault in {"artifact", "version", "checksum"}:
        ref = bindings[0].artifact.model_copy(
            update={
                {"artifact": "artifact_id", "version": "artifact_version", "checksum": "checksum"}[
                    fault
                ]: uuid4() if fault == "artifact" else 2 if fault == "version" else "b" * 64
            }
        )
        bindings[0] = bindings[0].model_copy(update={"artifact": ref})
        approved = replace(approved, source_bindings=tuple(bindings))
    elif fault == "logical_source":
        bindings[0] = bindings[0].model_copy(
            update={"source": bindings[0].source.model_copy(update={"fixture_key": "other"})}
        )
        approved = replace(approved, source_bindings=tuple(bindings))
    elif fault == "manifest":
        assert approved.request_manifest is not None
        approved = replace(
            approved,
            request_manifest=approved.request_manifest.model_copy(
                update={"preset_checksum": "b" * 64}
            ),
        )
    else:
        approved = replace(approved, content=approved.content + b" ")
    with pytest.raises((InvalidMutation, ValidationError)):
        required_source_observations(approved, f.m.request)


@pytest.mark.parametrize("version", [15, 16, 17, 26])
async def test_complete_copyable_fact_input_is_accepted_but_file_metadata_plan_is_not(
    version: int,
) -> None:
    incomplete, approved = prepared(version=version)
    wanted = required_source_observations(approved, incomplete.m.request)
    with pytest.raises(AgentDecisionError, match=r"agent\.request_observations_uncovered"):
        await check(incomplete, wanted)
    f, approved = prepared(facts=True, version=version)
    wanted = required_source_observations(approved, f.m.request)
    copied = DocumentFactsInput.model_validate_json(
        f.decision["plan"][0]["arguments_json"], strict=True
    )
    assert copied == wanted.items[0].facts_input()
    result = await check(f, wanted)
    assert result.requirements == wanted and result.planned_tool_operations == 1
    assert "agent.request_observations_uncovered" not in STRUCTURAL_REASONS


@pytest.mark.parametrize("version", [15, 16, 17, 26])
async def test_new_profile_cannot_silently_drop_the_required_authority(version: int) -> None:
    f, _ = prepared(facts=True, version=version)
    assert observation_release(f.m.release)
    with pytest.raises(AgentDecisionError, match=r"agent\.request_observations_unbound"):
        await check(f, None)
    old, _ = prepared(version=14)
    assert not observation_release(old.m.release)
    result = await check(old, None)
    assert result.requirements is None


@pytest.mark.parametrize("duplicate", [True, False])
@pytest.mark.parametrize("version", [16, 17])
async def test_compact_prompt_does_not_accept_conflicting_or_metadata_source_fields(
    duplicate: bool,
    version: int,
) -> None:
    f, approved = prepared(facts=True, version=version)
    wanted = required_source_observations(approved, f.m.request)
    step = f.decision["plan"][0]
    # The failed real output copied the complete argument and then referenced
    # generated source.facts as though it were inside the original document.
    step["input_references"] = [
        {
            "parameter": "document",
            "value": {
                "kind": "source_field",
                "source": wanted.items[0].artifact.model_dump(mode="json"),
                "path": ["facts", "document"],
            },
        }
    ]
    if not duplicate:
        arguments = json.loads(step["arguments_json"])
        arguments.pop("document")
        step["arguments_json"] = json.dumps(arguments)
    reason = "argument_sources_conflict" if duplicate else "source_field_missing"
    with pytest.raises(AgentDecisionError, match=rf"agent\.{reason}"):
        await check(f, wanted)


async def test_v17_summary_only_output_is_rejected_without_filling_required_fields() -> None:
    f, approved = prepared(facts=True, version=17)
    f.decision = {"goal_summary": "只输出摘要", "rationale": "结构未完成"}
    before = json.dumps(f.decision)
    with pytest.raises(StructuredOutputError, match="schema_validation"):
        await check(f, required_source_observations(approved, f.m.request))
    assert json.dumps(f.decision) == before


@pytest.mark.parametrize("disposition", ["execute", "request_input", "request_approval"])
@pytest.mark.parametrize("omitted", [True, False])
async def test_v17_never_supplies_a_missing_selected_skill_for_a_nonempty_plan(
    disposition: str, omitted: bool
) -> None:
    f, approved = prepared(facts=True, version=17)
    f.decision["disposition"] = disposition
    if disposition != "execute":
        f.decision["semantics"]["logical_skill_key"] = None
    if disposition == "request_input":
        f.decision["semantics"]["missing_input_keys"] = ["artifact_reference"]
        f.decision["missing_inputs"] = [
            {
                "step_key": f.decision["plan"][0]["step_key"],
                "parameter": "document",
                "input_schema_checksum": "a" * 64,
                "reason": "Malformed proposal software boundary",
            }
        ]
    if omitted:
        del f.decision["selected_skill"]
    else:
        f.decision["selected_skill"] = None
    before = json.dumps(f.decision)
    with pytest.raises(AgentDecisionError, match=r"agent\.selected_skill_not_planned"):
        await check(f, required_source_observations(approved, f.m.request))
    assert json.dumps(f.decision) == before


@pytest.mark.parametrize(
    "fault", ["partial", "document", "version", "checksum", "disabled", "task", "revision"]
)
@pytest.mark.parametrize("version", [15, 16, 17])
async def test_validated_plan_still_needs_complete_same_source_and_current_context(
    fault: str,
    version: int,
) -> None:
    f, approved = prepared(facts=True, version=version)
    wanted = required_source_observations(approved, f.m.request)
    step = f.decision["plan"][0]
    value = json.loads(step["arguments_json"])
    if fault == "partial":
        value["locators"] = value["locators"][:-1]
    elif fault in {"document", "version", "checksum"}:
        value["document"][
            {
                "document": "document_key",
                "version": "document_version",
                "checksum": "expected_checksum",
            }[fault]
        ] = (
            "other-logical-document"
            if fault == "document"
            else 2
            if fault == "version"
            else "b" * 64
        )
    elif fault == "disabled":
        f.status = "disabled"
    else:
        wanted = wanted.model_copy(
            update={"task_id": uuid4()} if fault == "task" else {"input_revision": 2}
        )
    step["arguments_json"] = json.dumps(value)
    with pytest.raises(AgentDecisionError):
        await check(f, wanted)


async def facts_output(wanted: SourceObservationRequirements) -> DocumentFactsOutput:
    item = wanted.items[0]
    source = next(
        f
        for f in evaluation_preset().fixtures
        if f.reference().fixture_key == item.document.document_key
        and f.version == item.document.document_version
    )
    raw = source.content_utf8.encode()

    class ReadPort:
        async def read_document(self, request: DocumentReadInput) -> DocumentReadOutput:
            assert request == item.document
            return DocumentReadOutput(
                request_key="pure-observation-test",
                receipt_id=uuid4(),
                service_version="gridcrew.synthetic-document-service.v1",
                document_key=request.document_key,
                document_version=request.document_version,
                checksum=source.checksum,
                media_type=source.media_type,
                size_bytes=len(raw),
                content_base64=base64.b64encode(raw).decode(),
                data_time=datetime.now(UTC),
            )

    return await extract_document_facts(item.facts_input(), ReadPort())


async def assembled_output(
    f: DecisionFixture,
    output: DocumentReadOutput | DocumentFactsOutput,
) -> TaskDeliveryContent:
    """Actual final serialization over a declared result port, not native/SQL authority."""
    inputs = ModelCallInputs.model_validate(
        f.m.request.model_dump(
            exclude={
                "call_key",
                "request_hash",
                "budget_reservation_id",
            }
        )
    )
    ref = AgentDecisionEvidenceReference(
        evidence_id=uuid4(),
        evidence_checksum="a" * 64,
        call_id=uuid4(),
        receipt_id=uuid4(),
        identity=decision_identity(inputs),
        result="checked_candidate",
        reason_code="agent.decision.checked_candidate",
    )
    invocation = ModelInvocationReference(
        call_id=ref.call_id,
        receipt_id=ref.receipt_id,
        request_hash=model_request_hash(inputs),
        state="candidate",
        reason_code="model.candidate",
    )
    c = inputs.context
    decision = TaskAgentDecisionRequest(
        tenant_id=c.scope.tenant_id,
        task_id=c.owner_id,
        inputs=inputs,
        cognition=CognitiveStepResult(invocation=invocation, decision=ref),
    )
    capability = f.tool if isinstance(output, DocumentReadOutput) else f.skill
    plan = TaskAgentPlan(
        decision=ref,
        disposition="execute",
        requires_approval=False,
        steps=(TaskAgentStep(step_key="verify", capability=capability, tool_operations=1),),
    )
    receipt = TaskAgentReceipt(
        step_key="verify",
        capability=capability,
        execution_id=uuid4(),
        output=PayloadReference(
            artifact_id=uuid4(),
            artifact_version=1,
            checksum=payload_checksum(output.model_dump(mode="json")),
        ),
        evidence_id=uuid4(),
        evidence_checksum="b" * 64,
        tool_operations=1,
    )
    request = TaskAgentDeliveryRequest(decision=decision, plan=plan, receipts=(receipt,))

    class Results:
        async def read_delivery(
            self, actual: TaskAgentDeliveryRequest
        ) -> dict[str, FrozenContract]:
            assert actual == request
            return {"verify": output}

    return await TaskAgentDeliveryAssembler(Results()).prepare(request)


async def test_read_body_is_not_mistaken_for_fields_retained_in_the_final_artifact() -> None:
    f, approved = prepared(facts=True)
    wanted = required_source_observations(approved, f.m.request)
    item = wanted.items[0]
    fixture = next(
        value
        for value in evaluation_preset().fixtures
        if value.reference().fixture_key == item.document.document_key
        and value.version == item.document.document_version
    )
    raw = fixture.content_utf8.encode()
    read = DocumentReadOutput(
        request_key="serialization-only",
        receipt_id=uuid4(),
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=item.document.document_key,
        document_version=item.document.document_version,
        checksum=item.document.expected_checksum,
        media_type=fixture.media_type,
        size_bytes=len(raw),
        content_base64=base64.b64encode(raw).decode(),
        data_time=datetime.now(UTC),
    )
    material = await assembled_output(f, read)
    facts = json.loads(material.content)["results"][0]["result"]["facts"]
    assert "content_base64" not in facts and "records" not in facts and "record_count" not in facts
    with pytest.raises(ObservationCoverageError):
        require_delivered_observations(wanted, f.m.request, {"read": read})
    metadata = wanted.model_copy(
        update={"items": (item.model_copy(update={"locators": ("$sha256", "$byte_length")}),)}
    )
    require_delivered_observations(metadata, f.m.request, {"read": read})
    checked = await check(f, wanted)
    contract = next(value for value in f.contracts if value.input_type is DocumentReadInput)
    step = CheckedAgentStep(
        checked.steps[0].proposal,
        contract,
        item.document.model_dump_json(),
        (),
    )
    with pytest.raises(ObservationCoverageError):
        require_planned_observations(wanted, f.m.request, replace(checked, steps=(step,)))


async def test_docfacts_fields_are_present_in_the_actual_final_artifact() -> None:
    f, approved = prepared(facts=True)
    wanted = required_source_observations(approved, f.m.request)
    output = await facts_output(wanted)
    material = await assembled_output(f, output)
    retained = json.loads(material.content)["results"][0]["result"]["facts"]["facts"]
    assert {value["locator"] for value in retained} == set(wanted.items[0].locators)
    assert (
        next(value["value_json"] for value in retained if value["locator"] == "records.0.name")
        == '"甲"'
    )
    require_delivered_observations(wanted, f.m.request, {"facts": output})


async def test_actual_fact_extraction_covers_delivery_without_reading_expected_values() -> None:
    f, approved = prepared(facts=True)
    wanted = required_source_observations(approved, f.m.request)
    output = await facts_output(wanted)
    assert next(f.value_json for f in output.facts if f.locator == "records.0.name") == '"甲"'
    require_delivered_observations(wanted, f.m.request, {"actual": output})


@pytest.mark.parametrize(
    "fault", ["missing", "document", "version", "checksum", "artifact_only", "conflict", "context"]
)
async def test_actual_delivery_rejects_missing_conflicting_or_unbound_facts(fault: str) -> None:
    f, approved = prepared(facts=True)
    wanted = required_source_observations(approved, f.m.request)
    output = await facts_output(wanted)
    values: dict[str, FrozenContract] = {"actual": output}
    if fault == "missing":
        values["actual"] = output.model_copy(update={"facts": output.facts[:-1]})
    elif fault in {"document", "version", "checksum"}:
        values["actual"] = output.model_copy(
            update={
                {"document": "document_key", "version": "document_version", "checksum": "checksum"}[
                    fault
                ]: "same-bytes-other-document"
                if fault == "document"
                else 2
                if fault == "version"
                else "b" * 64
            }
        )
    elif fault == "artifact_only":
        values = {
            "file": FileVerificationOutputV2(
                artifact=wanted.items[0].artifact,
                media_type="application/json",
                size_bytes=81,
                line_count=1,
                checks=("version", "sha256", "size", "media_type", "utf8", "json"),
                record_count=2,
            )
        }
    elif fault == "conflict":
        first = output.facts[0].model_copy(update={"value_json": '"wrong"'})
        values["conflict"] = output.model_copy(update={"facts": (first, *output.facts[1:])})
    else:
        wanted = wanted.model_copy(update={"task_id": uuid4()})
    with pytest.raises(ObservationCoverageError):
        require_delivered_observations(wanted, f.m.request, values)


async def test_legal_request_input_is_not_turned_into_an_automatic_plan() -> None:
    f, approved = prepared(facts=True)
    f.decision["semantics"].update(logical_skill_key=None, missing_input_keys=["source_version"])
    f.request_input("document")
    wanted = required_source_observations(approved, f.m.request)
    result = await check(f, wanted)
    assert result.proposal.disposition == "request_input" and result.steps[
        0
    ].missing_parameters == ("document",)
