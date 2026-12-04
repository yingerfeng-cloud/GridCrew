"""Software-only composition and input/history checks; no model-routing pass claim."""

import hashlib
import json
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application.acceptance_decisions import native_argument_decision_validator
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.file_inspection_v3 import inspect_file_bytes_v3, verify_file_v3
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_contracts.file_inspection_v3 import FileInspectionInputV3, FileInspectionOutputV3
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.fixtures.m3_file_v3_results import v3_decision
from tests.test_m3_governance_v19_input_capacity import TARGETS, visible_size
from tests.test_m3_governance_v25_wire_metadata import expand
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


def test_original_failed_run_prompt_is_preserved_and_new_definition_is_bounded() -> None:
    old = acceptance_prompt_definition(version=27)
    current = acceptance_prompt_definition(version=28)
    assert (
        payload_checksum(old.model_dump(mode="json"))
        == "315f4b2eac894be98bbdf8e26ad9e714c7c35815ef01277008e14a8f90789657"
    )
    assert len(current.instructions.encode()) < len(old.instructions.encode())
    assert acceptance_request_view_version(current) == 5
    assert acceptance_request_view_version(current.model_copy(update={"name": old.name})) == 1


@pytest.mark.parametrize("role", ["source_cite", "file_verify", "delivery_review"])
@pytest.mark.parametrize("case_id", [c.case_id for c in evaluation_preset().cases])
def test_complete_original_requests_and_native_provider_envelopes_remain_bound(
    role: str, case_id: str
) -> None:
    fixture, approved = bound_fixture(role, version=28, case_id=case_id)
    m = fixture.m
    validator = native_argument_decision_validator()
    m.validator = cast(Any, validator)
    m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),),
        agent_capabilities=tuple(m.composer._agent_contracts.values()),
        compact_schema_annotations=True,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    fixture.rebind()
    messages = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    user = json.loads(json.loads(messages)[1]["content"])
    assert user["task_request"]["goal"] == json.loads(approved.content)["goal"]
    assert not {
        "case_id",
        "expected_disposition",
        "expected_skill_key",
        "outside_responsibility",
    }.intersection(user["task_request"])
    for raw in (messages, repair(messages)):
        boundary = observe_input_boundary(
            m.request,
            raw,
            case_id,
            estimated_contexts_enabled=True,
            approved_case_input=approved,
            expected_request_view_version=5,
        )
        assert not boundary.violations
        for descriptor in TARGETS:
            wire = _encode_text_chat_payload(
                m.request,
                ModelTargetDescriptor.model_validate(descriptor),
                raw,
                regular_service_tier=True,
            )
            assert visible_size(wire) <= m.request.max_input_tokens == 8000
            restored = expand(json.loads(wire)["messages"])
            assert json.loads(restored[1]["content"]) == json.loads(json.loads(raw)[1]["content"])


async def test_two_independent_file_steps_produce_byte_difference_facts_without_a_diff_tool() -> (
    None
):
    # The JSON values are equal; the actual encodings and lengths differ. These
    # are synthetic software inputs, not supplied evaluation answers or model output.
    originals = (b'{"records":[{"value":"same"}]}', b'{ "records": [ {"value": "same"} ] }')
    d = v3_decision(originals[0])
    second = d.m.references[1].model_copy(
        update={"artifact_id": UUID(int=9191), "checksum": hashlib.sha256(originals[1]).hexdigest()}
    )
    d.m.references = (*d.m.references, second)
    d.m.sources = (
        *d.m.sources,
        replace(
            d.m.sources[1],
            content=originals[1],
            checksum=second.checksum,
            size_bytes=len(originals[1]),
        ),
    )
    d.rebind()
    d.decision["identity"] = decision_identity(d.m.request).model_dump(mode="json")
    steps = []
    contents = {}
    for key, ref, raw in zip(("first", "second"), d.m.references[1:], originals, strict=True):
        step = d.step(key)
        arguments = json.loads(step["arguments_json"])
        arguments.update(artifact=ref.model_dump(mode="json"), expected_size_bytes=len(raw))
        step["arguments_json"] = json.dumps(arguments)
        steps.append(step)
        contents[ref.artifact_id] = raw
    d.decision["plan"] = steps
    checked = await d.check()
    assert checked.planned_tool_operations == 2

    class OriginalBytes:
        async def inspect_file(self, request: FileInspectionInputV3) -> FileInspectionOutputV3:
            raw = contents[request.artifact.artifact_id]
            assert hashlib.sha256(raw).hexdigest() == request.artifact.checksum
            return inspect_file_bytes_v3(request, raw)

    receipts = []
    for checked_step in checked.steps:
        request = checked.materialize(checked_step.proposal.step_key, {})
        assert type(request) is FileInspectionInputV3
        receipts.append(await verify_file_v3(request, OriginalBytes()))
    facts = [{f.locator: json.loads(f.value_json) for f in r.facts} for r in receipts]
    assert facts[0]["$sha256"] != facts[1]["$sha256"]
    assert facts[0]["$byte_length"] != facts[1]["$byte_length"]
    assert facts[0]["records.0.value"] == facts[1]["records.0.value"] == "same"


@pytest.mark.parametrize("repaired", [False, True])
async def test_v28_initial_and_repair_history_are_independently_rebuilt_read_only(
    monkeypatch: pytest.MonkeyPatch, repaired: bool
) -> None:
    await check_history(monkeypatch, repaired, 28)
