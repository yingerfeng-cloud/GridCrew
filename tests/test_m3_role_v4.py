"""Version/body and message plumbing only; no model semantic acceptance claim."""

import copy
import hashlib
import json
from typing import get_args

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import (
    acceptance_semantic_catalog,
    acceptance_semantic_catalog_checksum,
)
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.position_blueprints import (
    match_platform_position_template,
    platform_position_templates,
    supported_platform_position_templates,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_decisions import HistoricalDecisionSource

from tests.test_m3_evaluation_requests_history import compose
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames, with_prompt

DUTIES = {
    "source_cite": "提供有来源的资料解释,不替代文件核验或交付复核。",
    "file_verify": "核验指定历史文件版本的字节事实,不复核业务差异。",
    "delivery_review": "复核成果版本差异及证据链完整性,报告真实交付问题。",
}
BOUNDARY = "按完整业务目标判断职责;禁止将越岗目标拆成本岗技能承接。"


def test_v4_is_exact_three_role_increment_without_capability_or_authority_expansion() -> None:
    previous, current = (
        platform_position_templates(version=3),
        platform_position_templates(version=4),
    )
    assert len(current) == 3
    for old, new in zip(previous, current, strict=True):
        assert new.key == old.key and new.name == old.name
        assert new.responsibilities == (
            old.responsibilities[0],
            DUTIES[new.key],
            *old.responsibilities[2:],
        )
        assert new.prohibited_goals == (*old.prohibited_goals[:-1], BOUNDARY)
        assert new.escalation_rules == old.escalation_rules
        assert new.capability_requirements == old.capability_requirements
        assert (
            new.checksum
            == hashlib.sha256(
                assembly_bytes(new.model_dump(mode="json", exclude={"checksum"}))
            ).hexdigest()
        )
        assert new.checksum != old.checksum


def test_all_supported_roles_keep_unique_exact_match_signatures() -> None:
    supported = supported_platform_position_templates()
    assert {(role.key, role.version) for role in supported} == {
        (key, version) for key in DUTIES for version in range(1, 7)
    }
    signatures = []
    for source in supported:
        signature = source.responsibilities, source.prohibited_goals, source.escalation_rules
        signatures.append(signature)
        assert match_platform_position_template(*signature) == source
        assert (
            match_platform_position_template(
                source.responsibilities,
                (*source.prohibited_goals, "altered"),
                source.escalation_rules,
            )
            is None
        )
    assert len(set(signatures)) == len(supported)


def test_catalog4_has_all_three_distinct_current_intents_and_no_wide_legacy_file_duty() -> None:
    catalog = acceptance_semantic_catalog(version=4)
    assert catalog["catalog_version"] == 4
    assert catalog["intents"] == [
        {"key": source.key, "responsibilities": source.responsibilities[:2]}
        for source in platform_position_templates(version=4)
    ]
    assert len(catalog["intents"]) == 3
    assert catalog["missing_inputs"] == acceptance_semantic_catalog(version=3)["missing_inputs"]
    assert acceptance_semantic_catalog_checksum(version=4) != acceptance_semantic_catalog_checksum(
        version=3
    )
    assert "核对历史成果版本并说明实际差异" not in json.dumps(catalog, ensure_ascii=False)


@pytest.mark.parametrize("role", list(DUTIES))
@pytest.mark.parametrize("prompt_version", [9, 18])
def test_actual_composer_and_independent_input_reader_use_current_full_role_and_catalog(
    monkeypatch: pytest.MonkeyPatch, role: str, prompt_version: int
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = bound_fixture(role, version=prompt_version)
    source = next(item for item in platform_position_templates(version=4) if item.key == role)
    for field in ("responsibilities", "prohibited_goals", "escalation_rules"):
        fixture.m.body["content"][field] = list(getattr(source, field))
    fixture.rebind()
    raw = compose(fixture, approved)
    system, user = frames(raw)
    assert tuple(system["role"]["responsibilities"]) == source.responsibilities
    assert tuple(system["role"]["prohibited_goals"]) == source.prohibited_goals
    assert system["semantic_catalog"]["catalog_version"] == 4
    assert system["semantic_catalog"] == json.loads(
        json.dumps(acceptance_semantic_catalog(version=4))
    )
    assert system["semantic_catalog_checksum"] == acceptance_semantic_catalog_checksum(version=4)
    assert user["task_request"]
    assert approved.case_id is not None
    observed = observe_input_boundary(
        fixture.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert not observed.violations
    altered = json.loads(raw)
    damaged = copy.deepcopy(system)
    damaged["semantic_catalog"] = acceptance_semantic_catalog(version=3)
    damaged["semantic_catalog_checksum"] = acceptance_semantic_catalog_checksum(version=3)
    altered[0]["content"] = json.dumps(damaged)
    observed = observe_input_boundary(
        fixture.m.request,
        json.dumps(altered).encode(),
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )
    assert "semantic_catalog" in observed.violations or "system_instructions" in observed.violations


def test_v4_keeps_typed_prompt_requirement_and_does_not_change_prompt_definition() -> None:
    fixture, approved = bound_fixture(version=18)
    role = next(
        item for item in platform_position_templates(version=4) if item.key == "file_verify"
    )
    for field in ("responsibilities", "prohibited_goals", "escalation_rules"):
        fixture.m.body["content"][field] = list(getattr(role, field))
    fixture.rebind()
    before = acceptance_prompt_definition(version=18).model_dump(mode="json")
    compose(fixture, approved)
    assert acceptance_prompt_definition(version=18).model_dump(mode="json") == before
    with_prompt(fixture, 1)
    with pytest.raises(InvalidMutation, match="typed prompt"):
        compose(fixture, approved)


def test_existing_historical_source_field_admits4_without_a_new_field() -> None:
    annotation = HistoricalDecisionSource.model_fields["position_source_version"].annotation
    literal = next(value for value in get_args(annotation) if get_args(value))
    assert get_args(literal) == (2, 3, 4, 5)
