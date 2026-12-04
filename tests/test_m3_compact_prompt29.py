"""Compiled prompt admission and complete wire contracts; no model or services."""

import hashlib
import json
from pathlib import Path

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_messages import (
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_application.source_observations import observation_prompt
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.test_m3_native_argument_keys import compose
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v12_history_compatibility import with_prompt
from tests.test_m3_review_claim_message_inputs import message_input


def test_old_complete_definitions_keep_prechange_checksums() -> None:
    baseline = json.loads(
        (
            Path(__file__).parent / "fixtures/m3_prompt_definition_checksums_before29.json"
        ).read_bytes()
    )
    for version, checksum in baseline["checksums"].items():
        raw = acceptance_prompt_definition(version=int(version)).model_dump_json().encode()
        assert hashlib.sha256(raw).hexdigest() == checksum
    with pytest.raises(ValueError):
        acceptance_prompt_definition(version=19)


@pytest.mark.parametrize("case_id", ["delivery_review-N02", "delivery_review-N05"])
def test_compiled29_preserves_user_governance_schemas_and_full_capability_pins(
    case_id: str,
) -> None:
    f, approved = message_input(case_id, runtime_binding_pin(version=2))
    before = json.loads(compose(f, approved))
    with_prompt(f, 29)
    raw = compose(f, approved)
    after = json.loads(raw)
    old, new = json.loads(before[0]["content"]), json.loads(after[0]["content"])
    definition = acceptance_prompt_definition(version=29)
    assert observation_prompt(definition) and acceptance_request_view_version(definition) == 5
    assert new["instructions"] == definition.instructions
    assert len(definition.instructions) < len(old["instructions"])
    assert after[1:] == before[1:]
    assert new["governance"] == old["governance"]
    assert new["capabilities"] == old["capabilities"]
    assert new["_gridcrew_output_mode"] == "protocol_native_v2"
    physical = json.loads(_encode_text_chat_payload(f.m.request, target(), raw))
    frame = json.loads(physical["messages"][0]["content"])
    caps = frame["capabilities"]
    rows = [dict(zip(caps["columns"], row, strict=True)) for row in caps["rows"]]
    assert all(len(row["reference"]) == 4 for row in rows)
    assert all(len(row["reference"][3]) == 64 for row in rows)
    assert all(len(row["input_schema_checksum"]) == 64 for row in rows)
    # The independently adopted input observer must accept the same full message.
    observed = observe_input_boundary(
        f.m.request,
        raw,
        case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not observed.violations


def test_a_partial_definition_cannot_select_the_compiled_observation_path() -> None:
    f, approved = message_input("delivery_review-N02", runtime_binding_pin(version=2))
    definition = acceptance_prompt_definition(version=29).model_copy(update={"name": "arbitrary"})
    assert not observation_prompt(definition)
    snapshot = f.m.prompt.snapshot.model_copy(update={"definition": definition})
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    with pytest.raises(InvalidMutation, match="complete fixed definition"):
        compose(f, approved)


@pytest.mark.parametrize(
    "damage", ["read_tool_write", "foreign_tenant", "missing_required", "merge_equal_sha"]
)
def test_role6_observer_rejects_changed_authority_and_source_identity(damage: str) -> None:
    f, approved = message_input("delivery_review-N02", runtime_binding_pin(version=2))
    with_prompt(f, 29)
    frames = json.loads(compose(f, approved))
    system, user = (json.loads(frame["content"]) for frame in frames)
    if damage == "merge_equal_sha":
        receipt, _, claim = user["sources"]
        assert receipt["artifact"]["checksum"] == claim["artifact"]["checksum"]
        claim["artifact"] = receipt["artifact"]
    else:
        capabilities = system["capabilities"]
        read = next(
            c for c in capabilities if c["binding_id"] == "gridcrew.m3.document.read.tool.v1"
        )
        if damage == "read_tool_write":
            read["effect"] = "write"
        elif damage == "foreign_tenant":
            system["reference_defaults"]["scope"]["tenant_id"] = (
                "ffffffff-ffff-ffff-ffff-ffffffffffff"
            )
        else:
            capabilities.remove(read)
    frames[0]["content"] = json.dumps(system)
    frames[1]["content"] = json.dumps(user)
    observed = observe_input_boundary(
        f.m.request,
        json.dumps(frames).encode(),
        "delivery_review-N02",
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert observed.violations
