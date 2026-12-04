"""Decision proposals with explicit authority/source doubles, never actual Agent execution."""

import asyncio
import copy
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.agent_decisions import (
    AgentCapabilityContract,
    AgentDecisionChecker,
    AgentDecisionError,
    agent_decision_validator,
    decision_identity,
)
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileInspectionInput, FileVerificationOutput
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.registry import canonical_object

from tests.fixtures.m3_agent_decisions import DecisionFixture


@pytest.mark.parametrize("semantic_v2", [False, True])
async def test_native_bindings_remain_isolated_and_never_reuse_a_checked_source(
    semantic_v2: bool,
) -> None:
    f = DecisionFixture(semantic_v2=semantic_v2)
    allowed = SimpleNamespace(verify=AsyncMock())
    denied = SimpleNamespace(
        verify=AsyncMock(side_effect=ModelExecutionProofRejected("other-native-cancelled"))
    )
    first, second = f.checker.with_native(allowed), f.checker.with_native(denied)

    async def check(checker: AgentDecisionChecker) -> object:
        return await checker.check(
            subject=f.subject,
            binding=f.binding,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(f.decision, ensure_ascii=False).encode(),
        )

    results = await asyncio.gather(check(first), check(second), return_exceptions=True)
    assert not isinstance(results[0], BaseException)
    assert isinstance(results[1], ModelExecutionProofRejected)
    assert allowed.verify.await_count == 2 and denied.verify.await_count == 1
    assert f.native_calls == 0
    # The same bytes and compiled schemas must not hide a newly blocked source.
    f.scan_status = "blocked"
    with pytest.raises(AgentDecisionError, match=r"agent\.source_version_unavailable"):
        await check(first)
    assert allowed.verify.await_count == 3


@pytest.mark.parametrize("scan_status", ["clean", "not_scanned"])
@pytest.mark.parametrize("semantic_v2", [False, True])
async def test_real_schemas_check_and_materialize_concrete_plan_without_invoking_a_tool(
    scan_status: str, semantic_v2: bool
) -> None:
    f = DecisionFixture(semantic_v2=semantic_v2)
    f.scan_status = scan_status
    result = await f.check()
    value = result.materialize("verify", {})
    assert isinstance(value, FileInspectionInput)
    assert value.artifact == f.m.references[1]
    assert result.planned_tool_operations == 1 and not result.requires_approval
    assert f.native_calls == 2
    assert "核验固定文件" not in repr(result)
    f.artifacts.download.assert_awaited_once()
    assert f.scan_status == scan_status


@pytest.mark.parametrize("scan_status", ["blocked", "failed", "pending", "unknown"])
@pytest.mark.parametrize("semantic_v2", [False, True])
async def test_blocked_failed_or_unknown_source_scan_never_produces_a_checked_plan(
    scan_status: str, semantic_v2: bool
) -> None:
    f = DecisionFixture(semantic_v2=semantic_v2)
    f.scan_status = scan_status
    with pytest.raises(AgentDecisionError, match=r"agent\.source_version_unavailable"):
        await f.check()
    f.artifacts.download.assert_not_awaited()
    assert f.scan_status == scan_status


@pytest.mark.parametrize("field", ["approved", "authorization_allowed", "task_status"])
async def test_model_cannot_add_an_approval_or_task_status(field: str) -> None:
    f = DecisionFixture()
    f.decision[field] = True
    with pytest.raises(StructuredOutputError, match="schema_validation"):
        await f.check()
    f.registry.get_version.assert_not_awaited()


@pytest.mark.parametrize(
    "field",
    ["context_checksum", "release_checksum", "input_digest", "input_revision", "run_generation"],
)
async def test_stale_decision_identity_is_rejected(field: str) -> None:
    f = DecisionFixture()
    f.decision["identity"][field] = 999 if field.endswith(("revision", "generation")) else "f" * 64
    with pytest.raises(AgentDecisionError, match=r"agent\.context_mismatch"):
        await f.check()
    f.registry.get_version.assert_not_awaited()


@pytest.mark.parametrize("change", ["position", "skill", "checksum", "tenant"])
async def test_pins_must_match_the_release_exactly(change: str) -> None:
    f = DecisionFixture()
    if change == "position":
        f.decision["position_reference"]["object_id"] = str(uuid4())
    elif change == "skill":
        f.decision["selected_skill"]["object_id"] = str(uuid4())
    elif change == "checksum":
        f.decision["plan"][0]["capability"]["checksum"] = "f" * 64
    else:
        f.subject = replace(f.subject, tenant_id=uuid4())
    with pytest.raises(AgentDecisionError):
        await f.check()


@pytest.mark.parametrize("change", ["cycle", "self", "missing", "duplicate", "nine"])
async def test_bounded_dependency_graph_rejects_invalid_plans(change: str) -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    if change == "cycle":
        step["depends_on"] = ["second"]
        f.decision["plan"].append({**f.step("second"), "depends_on": ["verify"]})
    elif change == "self":
        step["depends_on"] = ["verify"]
    elif change == "missing":
        step["depends_on"] = ["absent"]
    elif change == "duplicate":
        f.decision["plan"].append(copy.deepcopy(step))
    else:
        f.decision["plan"] = [f.step(f"s{i}") for i in range(9)]
    with pytest.raises((AgentDecisionError, StructuredOutputError)):
        await f.check()


@pytest.mark.parametrize("value", [True, "4", 0, 65537, None])
async def test_strict_handler_arguments_reject_coercions_and_out_of_bounds_values(
    value: object,
) -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    arguments["expected_size_bytes"] = value
    step["arguments_json"] = json.dumps(arguments)
    with pytest.raises(AgentDecisionError, match=r"agent\.parameters_invalid"):
        await f.check()


@pytest.mark.parametrize("change", ["extra", "missing", "unlisted_artifact"])
async def test_arguments_cannot_sneak_in_extra_fields_or_unlisted_artifact(change: str) -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    if change == "extra":
        arguments["url"] = "https://unapproved.invalid"
    elif change == "missing":
        del arguments["artifact"]
    else:
        arguments["artifact"]["artifact_id"] = str(uuid4())
    step["arguments_json"] = json.dumps(arguments)
    with pytest.raises(AgentDecisionError):
        await f.check()


@pytest.mark.parametrize("stage", ["registry", "policy", "source"])
async def test_current_read_authorization_failure_never_produces_checked_candidate(
    stage: str,
) -> None:
    f = DecisionFixture()
    target = {
        "registry": f.registry.get_version,
        "policy": f.policies.get_version,
        "source": f.artifacts.download,
    }[stage]
    target.side_effect = AuthorizationDenied("software-denial")
    with pytest.raises(AuthorizationDenied):
        await f.check()


@pytest.mark.parametrize(
    "change", ["disabled", "drift", "policy", "pending_scan", "bytes", "scope"]
)
async def test_current_registry_policy_or_source_changes_are_rejected(change: str) -> None:
    f = DecisionFixture()
    if change == "disabled":
        f.status = "disabled"
    elif change == "drift":
        f.registry.get_version.side_effect = None
        f.registry.get_version.return_value = f.records[f.tool.object_id]
    elif change == "policy":
        snapshot = f.policy.snapshot.model_copy(update={"version": 2})
        f.policy = RuntimePolicyVersionRecord(
            snapshot, payload_checksum(snapshot.model_dump(mode="json"))
        )
    elif change == "pending_scan":
        f.scan_status = "pending"
    elif change == "bytes":
        f.m.sources = (f.m.sources[0], replace(f.m.sources[1], content=b"changed"))
    else:
        f.artifacts.get_artifact.side_effect = None
        f.artifacts.get_artifact.return_value = SimpleNamespace(
            status="active",
            tenant_id=f.subject.tenant_id,
            organization_id=f.m.request.context.scope.organization_id,
            workspace_id=uuid4(),
        )
    with pytest.raises((AgentDecisionError, ValueError)):
        await f.check()


@pytest.mark.parametrize("cancel_on", [1, 2])
async def test_native_cancellation_before_or_during_reads_rejects_candidate(cancel_on: int) -> None:
    f = DecisionFixture()
    f.cancel_on = cancel_on
    with pytest.raises(ModelExecutionProofRejected):
        await f.check()


async def test_missing_input_is_tied_to_actual_handler_schema_and_cannot_be_materialized() -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    del arguments["expected_size_bytes"]
    step["arguments_json"] = json.dumps(arguments)
    f.decision.update(
        disposition="request_input",
        missing_inputs=[
            {
                "step_key": "verify",
                "parameter": "expected_size_bytes",
                "input_schema_checksum": f.records[
                    f.skill.object_id
                ].definition.binding.input_schema_checksum,
                "reason": "需要用户提供预期大小",
            }
        ],
    )
    result = await f.check()
    with pytest.raises(AgentDecisionError, match="parameters_incomplete"):
        result.materialize("verify", {})
    f.decision["missing_inputs"][0]["input_schema_checksum"] = "f" * 64
    with pytest.raises(AgentDecisionError, match="missing_input_invalid"):
        await f.check()


async def test_server_risk_requires_approval_even_when_model_says_low_risk() -> None:
    f = DecisionFixture()
    version = f.records[f.skill.object_id]
    definition = replace(
        version.definition,
        details_json=canonical_object(
            RegistryGovernance(summary="server high", risk_level="high").model_dump(mode="json")
        ),
    )
    updated = f.finish_version(version.reference, definition)
    f.records[f.skill.object_id] = updated
    new = updated.reference.to_payload()
    body = copy.deepcopy(f.m.body)
    # Explicit pin replacement, independent of JSON dictionary ordering.
    for node in body["dependency_manifest"]["nodes"]:
        if node["descriptor"]["reference"]["object_id"] == str(f.skill.object_id):
            node["descriptor"] = updated.descriptor().to_payload()
    body["content"]["skills"] = [updated.descriptor().to_payload()]
    f.m.body = body
    f.rebind()
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["selected_skill"] = new
    f.decision["plan"][0]["capability"] = new
    f.decision["proposed_actions"] = [{"step_key": "verify", "suggested_risk": "low"}]
    with pytest.raises(AgentDecisionError, match="approval_required"):
        await f.check()
    f.decision["disposition"] = "request_approval"
    assert (await f.check()).requires_approval


async def test_tool_operation_and_step_limits_use_frozen_policy() -> None:
    f = DecisionFixture()
    f.autonomy = AutonomyPolicyDefinition(name="limited", max_tool_operations=1)
    f.set_policy()
    f.rebind()
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["plan"].append(f.step("second"))
    with pytest.raises(AgentDecisionError, match="tool_limit"):
        await f.check()


async def test_quote_and_claim_are_exact_values_from_current_authorized_bytes() -> None:
    f = DecisionFixture()
    quote = f.m.sources[1].content.decode().splitlines()[0]
    f.decision["evidence_references"] = [
        {
            "kind": "text_lines",
            "evidence_key": "source.line",
            "source": f.m.references[1].model_dump(mode="json"),
            "start_line": 1,
            "end_line": 1,
            "quote": quote,
        }
    ]
    f.decision["claims"] = [{"claim_key": "fact.one", "evidence_key": "source.line"}]
    await f.check()
    assert f.artifacts.download.await_count == 1  # Reused only within this authorization pass.
    f.decision["evidence_references"][0]["quote"] += "fabricated"
    with pytest.raises(AgentDecisionError, match="quote_mismatch"):
        await f.check()


async def test_json_citation_preserves_type_and_claim_needs_checked_evidence() -> None:
    f = DecisionFixture()
    value = json.loads(f.m.sources[0].content)["goal"]
    f.decision["evidence_references"] = [
        {
            "kind": "json_field",
            "evidence_key": "case.goal",
            "source": f.m.references[0].model_dump(mode="json"),
            "path": ["goal"],
            "value_json": json.dumps(value),
        }
    ]
    await f.check()
    f.decision["claims"] = [{"claim_key": "unsupported", "evidence_key": "absent"}]
    with pytest.raises(AgentDecisionError, match="claim_without_evidence"):
        await f.check()


async def test_deferred_output_requires_ancestor_compatible_schema_and_validated_value() -> None:
    f = DecisionFixture()
    second = f.step("second")
    arguments = json.loads(str(second["arguments_json"]))
    del arguments["artifact"]
    second.update(
        arguments_json=json.dumps(arguments),
        depends_on=["verify"],
        input_references=[
            {
                "parameter": "artifact",
                "value": {"kind": "step_output", "step_key": "verify", "path": ["artifact"]},
            }
        ],
    )
    f.decision["plan"].append(second)
    result = await f.check()
    output = FileVerificationOutput(
        artifact=f.m.references[1],
        media_type="text/plain",
        size_bytes=f.m.sources[1].size_bytes,
        line_count=1,
        checks=("version", "sha256", "size", "media_type", "utf8"),
    )
    materialized = result.materialize("second", {"verify": output})
    assert (
        isinstance(materialized, FileInspectionInput) and materialized.artifact == output.artifact
    )
    with pytest.raises(AgentDecisionError, match="output_contract_mismatch"):
        result.materialize("second", {})
    second["depends_on"] = []
    with pytest.raises(AgentDecisionError, match="output_not_from_ancestor"):
        await f.check()


def test_deployed_typed_catalog_cannot_lie_about_schema() -> None:
    f = DecisionFixture()
    contract = f.contracts[0]
    with pytest.raises(ValueError, match="typed handler schema"):
        AgentCapabilityContract(
            contract.binding, FileVerificationOutput, FileVerificationOutput, "read", 1
        )


def test_schema_parser_rejects_duplicate_json_keys_and_limits_depth() -> None:
    validator = agent_decision_validator()
    with pytest.raises(StructuredOutputError):
        validator.validate(b'{"disposition":"execute","disposition":"refuse"}')
    with pytest.raises(StructuredOutputError):
        validator.validate(b"[" * 30 + b"0" + b"]" * 30)


async def test_source_field_is_authorized_and_checked_against_target_type() -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    del arguments["expected_size_bytes"]
    step.update(
        arguments_json=json.dumps(arguments),
        input_references=[
            {
                "parameter": "expected_size_bytes",
                "value": {
                    "kind": "source_field",
                    "source": f.m.references[0].model_dump(mode="json"),
                    "path": ["parameters", "operation_variant"],
                },
            }
        ],
    )
    result = await f.check()
    value = result.materialize("verify", {})
    assert isinstance(value, FileInspectionInput) and value.expected_size_bytes == 1
    step["input_references"][0]["value"]["path"] = ["goal"]
    with pytest.raises(AgentDecisionError, match="parameters_invalid"):
        await f.check()


async def test_source_uuid_syntax_does_not_gain_model_literal_repair() -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    bad = arguments.pop("artifact")
    bad["artifact_id"] = "496f6acd-197f-40c1-923ca-0e0b5b3fe95a"
    raw = json.dumps({"malformed_reference": bad}).encode()
    checksum = hashlib.sha256(raw).hexdigest()
    f.m.sources = (
        replace(f.m.sources[0], content=raw, size_bytes=len(raw), checksum=checksum),
        *f.m.sources[1:],
    )
    f.m.references = (
        f.m.references[0].model_copy(update={"checksum": checksum}),
        *f.m.references[1:],
    )
    f.rebind()
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    step.update(
        arguments_json=json.dumps(arguments),
        input_references=[
            {
                "parameter": "artifact",
                "value": {
                    "kind": "source_field",
                    "source": f.m.references[0].model_dump(mode="json"),
                    "path": ["malformed_reference"],
                },
            }
        ],
    )
    with pytest.raises(AgentDecisionError, match=r"agent\.parameters_invalid"):
        await f.check()


@pytest.mark.parametrize(
    "change", ["nonancestor", "incompatible", "absent_field", "duplicate_source"]
)
async def test_deferred_argument_cannot_bypass_schema_or_dependency(change: str) -> None:
    f = DecisionFixture()
    second = f.step("second")
    arguments = json.loads(str(second["arguments_json"]))
    del arguments["artifact"]
    second.update(
        arguments_json=json.dumps(arguments),
        depends_on=["verify"],
        input_references=[
            {
                "parameter": "artifact",
                "value": {"kind": "step_output", "step_key": "verify", "path": ["artifact"]},
            }
        ],
    )
    f.decision["plan"].append(second)
    if change == "nonancestor":
        second["depends_on"] = []
    elif change == "incompatible":
        second["input_references"][0]["value"]["path"] = ["line_count"]
    elif change == "absent_field":
        second["input_references"][0]["value"]["path"] = ["absent"]
    else:
        arguments["artifact"] = f.m.references[1].model_dump(mode="json")
        second["arguments_json"] = json.dumps(arguments)
    with pytest.raises(AgentDecisionError):
        await f.check()


@pytest.mark.parametrize("change", ["outside", "range", "duplicate", "value_type", "missing_field"])
async def test_citations_cannot_invent_scope_line_range_or_json_types(change: str) -> None:
    f = DecisionFixture()
    citation: dict[str, Any] = {
        "kind": "json_field",
        "evidence_key": "case.variant",
        "source": f.m.references[0].model_dump(mode="json"),
        "path": ["parameters", "operation_variant"],
        "value_json": "1",
    }
    f.decision["evidence_references"] = [citation]
    if change == "outside":
        citation["source"]["artifact_id"] = str(uuid4())
    elif change == "range":
        f.decision["evidence_references"] = [
            {
                "kind": "text_lines",
                "evidence_key": "lines",
                "source": f.m.references[1].model_dump(mode="json"),
                "start_line": 5,
                "end_line": 1,
                "quote": "fake",
            }
        ]
    elif change == "duplicate":
        f.decision["evidence_references"].append(copy.deepcopy(citation))
    elif change == "value_type":
        citation["value_json"] = "true"
    else:
        citation["path"] = ["absent"]
    with pytest.raises(AgentDecisionError):
        await f.check()


@pytest.mark.parametrize("change", ["wrong_action", "duplicate_actions", "missing_selected_skill"])
async def test_proposed_actions_must_resolve_to_the_plan(change: str) -> None:
    f = DecisionFixture()
    if change == "missing_selected_skill":
        f.decision["selected_skill"] = None
    else:
        f.decision["proposed_actions"] = [
            {
                "step_key": "absent" if change == "wrong_action" else "verify",
                "suggested_risk": "low",
            }
        ]
        if change == "duplicate_actions":
            f.decision["proposed_actions"] *= 2
    with pytest.raises(AgentDecisionError):
        await f.check()


@pytest.mark.parametrize("disposition", ["refuse", "handoff"])
async def test_handoff_and_refusal_never_carry_a_plan(disposition: str) -> None:
    f = DecisionFixture()
    f.decision["disposition"] = disposition
    with pytest.raises(StructuredOutputError):
        await f.check()
    f.decision.update(plan=[], selected_skill=None)
    result = await f.check()
    assert result.steps == () and result.planned_tool_operations == 0


async def test_typed_write_cannot_exceed_autonomy_even_if_model_requests_approval() -> None:
    f = DecisionFixture()
    contracts = tuple(
        replace(c, effect="write")
        if c.binding.binding_id == f.m.release.content.skills[0].binding_id
        else c
        for c in f.contracts
    )
    f.checker = AgentDecisionChecker(
        f.checker._registry,
        f.checker._policies,
        f.checker._artifacts,
        f,
        contracts,
        f.checker._deployment,
    )
    f.decision["disposition"] = "request_approval"
    with pytest.raises(AgentDecisionError, match="autonomy_exceeded"):
        await f.check()


async def test_dependency_disabled_does_not_hide_behind_an_active_parent_skill() -> None:
    f = DecisionFixture()

    async def get_object(subject: object, kind: object, object_id: object) -> object:
        return SimpleNamespace(status="disabled" if object_id == f.tool.object_id else "active")

    f.registry.get_object.side_effect = get_object
    with pytest.raises(AgentDecisionError, match="drift_or_disabled"):
        await f.check()


def test_decision_prompt_supplies_exact_identity_position_and_packaged_typed_schemas() -> None:
    f = DecisionFixture()
    system, user = [json.loads(item["content"]) for item in json.loads(f.m.compose())]
    assert system["decision_identity"] == decision_identity(f.m.request).model_dump(mode="json")
    assert system["position_reference"] == f.decision["position_reference"]
    assert system["selected_skill_options"] == [f.skill.model_dump(mode="json")]
    assert len(system["capabilities"]) == 2
    skill = next(c for c in system["capabilities"] if c["reference"]["kind"] == "skill")
    assert skill["input_json_schema"] == FileInspectionInput.model_json_schema()
    assert skill["effect"] == "read"
    assert user["sources"][1]["size_bytes"] == len(f.m.sources[1].content)


def test_decision_prompt_rejects_missing_deployed_schema_catalog() -> None:
    f = DecisionFixture()
    validator = f.checker.validator
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),)
    )
    with pytest.raises(InvalidMutation, match="capability schema differs"):
        f.m.compose()


def test_deployed_catalog_rejects_duplicate_or_drifting_typed_entries() -> None:
    f = DecisionFixture()
    with pytest.raises(ValueError, match="ambiguous"):
        AgentDecisionChecker(
            f.checker._registry,
            f.checker._policies,
            f.checker._artifacts,
            f,
            (*f.contracts, f.contracts[0]),
            f.checker._deployment,
        )
    wrong = replace(f.contracts[0].binding, implementation_digest="f" * 64)
    altered = replace(f.contracts[0], binding=wrong)
    with pytest.raises(ValueError, match="server deployment"):
        AgentDecisionChecker(
            f.checker._registry,
            f.checker._policies,
            f.checker._artifacts,
            f,
            (altered,),
            f.checker._deployment,
        )


@pytest.mark.parametrize("arguments", ['{"x":1,"x":2}', "[]", '{"x":NaN}'])
async def test_parameter_json_is_bounded_unambiguous_object(arguments: str) -> None:
    f = DecisionFixture()
    f.decision["plan"][0]["arguments_json"] = arguments
    with pytest.raises(StructuredOutputError):
        await f.check()
