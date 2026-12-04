"""Complete reversible schema/metadata encoding, without changing business inputs or output."""

import copy
import json
from collections.abc import Callable
from importlib.resources.abc import Traversable
from typing import Any
from uuid import UUID

import pytest
from gridcrew_application import evaluation_case_judgments as judgments
from gridcrew_application import evaluation_input_rechecks as input_checks
from gridcrew_application import evaluation_message_sources as messages
from gridcrew_application import evaluation_prior_fault_inputs as priors
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_context_v5 import (
    expand_ordered_schema_context,
    ordered_schema_context,
)
from gridcrew_application.model_schema_context import fragment_context
from gridcrew_application.model_schema_vocabulary import expand_vocabulary_context
from gridcrew_contracts.assembly import AssetVersionContract

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames


def canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def system(child: dict[str, Any]) -> dict[str, Any]:
    position = AssetVersionContract.model_validate(
        {
            "kind": "position",
            "scope": {
                "tenant_id": str(UUID(int=1)),
                "organization_id": str(UUID(int=2)),
                "workspace_id": None,
            },
            "object_id": str(UUID(int=3)),
            "version": 1,
            "checksum": "a" * 64,
        }
    ).model_dump(mode="json")
    skill = {**position, "kind": "skill", "object_id": str(UUID(int=4))}
    root = {"type": "object", "properties": {"data": child}, "additionalProperties": False}
    return fragment_context(
        {
            "profile": "gridcrew.model.acceptance-context.v2",
            "position_reference": position,
            "capabilities": [
                {
                    "reference": skill,
                    "binding_id": "software.skill.v1",
                    "input_schema_checksum": "b" * 64,
                    "effect": "read",
                    "input_json_schema": root,
                    "output_json_schema": root,
                }
            ],
            "output_json_schema": root,
            "governance": {
                "limits": {
                    "maximum_level": "L3",
                    "high_risk_requires_approval": True,
                    "max_steps": 8,
                    "max_model_calls": 6,
                    "max_tool_operations": 4,
                    "max_automatic_seconds": 300,
                }
            },
            "untouched": {
                "properties": {"type": "literal"},
                "scope": {"schema_version": True},
                "$ref": "literal",
            },
        }
    )


@pytest.mark.parametrize(
    "child",
    [
        {"dependencies": {"credit_card": ["billing_address"]}},
        {"dependencies": {"credit_card": {"required": ["billing_address"]}}},
        {"dependencies": {"credit_card": {"format": "email"}}},
        {"dependencies": {"credit_card": {}}},
        {"dependentSchemas": {"credit_card": {"required": ["billing_address"]}}},
        {"type": "array", "items": {"type": "string"}},
        {"type": "array", "items": [{"type": "string"}, {"type": "integer"}]},
        {"type": "array", "items": False},
        {"type": ["null", "string"], "enum": [None, "type", "$ref"]},
        {"const": {"type": "object", "properties": {"$ref": "literal"}, "$s": "literal"}},
        {
            "$defs": {"FullBusinessDefinition": {"type": "string"}},
            "$ref": "#/$defs/FullBusinessDefinition",
        },
        {"anyOf": [True, False, {"type": "number", "minimum": 0}]},
    ],
)
def test_every_schema_constraint_and_business_literal_has_exact_ordered_inverse(
    child: dict[str, Any],
) -> None:
    before = system(child)
    coded = ordered_schema_context(before)
    assert canonical(expand_ordered_schema_context(coded)) == canonical(before)
    assert coded["untouched"] == before["untouched"]
    assert coded["governance"] == before["governance"]
    assert (
        coded["capabilities"][0]["reference"]["checksum"]
        == before["capabilities"][0]["reference"]["checksum"]
    )
    assert "scope" in before["position_reference"]


@pytest.mark.parametrize(
    "damage",
    [
        "profile",
        "keys",
        "types",
        "refs",
        "decode",
        "default_overlap",
        "default_bool",
        "default_missing",
        "default_extra",
    ],
)
def test_unknown_or_ambiguous_encoding_never_returns_a_weakened_context(damage: str) -> None:
    value = ordered_schema_context(system({"$ref": "#/literal"}))
    metadata = value["schema_node_encoding"]
    if damage == "profile":
        value["profile"] = "gridcrew.model.acceptance-context.unknown"
    elif damage == "keys":
        metadata["keys"].append(metadata["keys"][0])
    elif damage == "types":
        metadata["types"][0] = "object"
    elif damage == "refs":
        metadata["refs"].append("unused")
    elif damage == "decode":
        metadata["decode"] = "different rules"
    elif damage == "default_overlap":
        value["position_reference"]["schema_version"] = 1
    elif damage == "default_bool":
        value["reference_defaults"]["schema_version"] = True
    elif damage == "default_missing":
        del value["position_reference"]["checksum"]
    else:
        value["reference_defaults"]["unrecognized"] = True
    with pytest.raises(ValueError):
        expand_ordered_schema_context(value)


def test_v5_is_exact_v4_semantics_and_preserves_complete_business_message() -> None:
    fixture, approved = bound_fixture(version=18)
    m = fixture.m
    old = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        context_profile="gridcrew.model.acceptance-context.v4",
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    new = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
    )
    before, user = frames(old)
    coded, new_user = frames(new)
    assert coded["profile"] == "gridcrew.model.acceptance-context.v5"
    assert canonical(expand_ordered_schema_context(coded)) == canonical(
        expand_vocabulary_context(before)
    )
    assert canonical(user) == canonical(new_user)
    assert len(new) < len(old)
    assert approved.case_id is not None
    result = observe_input_boundary(
        m.request,
        new,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not result.violations and result.messages_checksum
    bad = json.loads(new)
    broken = copy.deepcopy(coded)
    broken["schema_node_encoding"]["keys"].append("unused")
    bad[0]["content"] = canonical(broken).decode()
    assert observe_input_boundary(
        m.request,
        canonical(bad),
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    ).violations


class ChangedSource:
    def __init__(self, path: Traversable) -> None:
        self.path = path

    def joinpath(self, *parts: str) -> "ChangedSource":
        return ChangedSource(self.path.joinpath(*parts))

    def read_bytes(self) -> bytes:
        raw = self.path.read_bytes()
        return raw + b"\n# different codec" if self.path.name == "model_context_v5.py" else raw


@pytest.mark.parametrize("kind", ["input", "messages", "case", "prior"])
def test_actual_codec_bytes_are_in_each_consumers_source_closure(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    module = {"input": input_checks, "messages": messages, "case": judgments, "prior": priors}[kind]
    computations: dict[str, Callable[[], str]] = {
        "input": lambda: input_checks.input_recheck_verifier_checksum(estimated_inputs=True),
        "messages": messages.message_reconstruction_verifier_checksum,
        "case": lambda: judgments.case_judgment_verifier_checksum(usage_based=True),
        "prior": priors.prior_fault_input_verifier_checksum,
    }
    compute = computations[kind]
    original = module.files
    before = compute()
    monkeypatch.setattr(module, "files", lambda name: ChangedSource(original(name)))
    assert compute() != before
