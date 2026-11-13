"""Only the exact new delivery profile is added; all historical graph guards remain."""

import json
from importlib import import_module

import pytest
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint

from scripts.m3_database_support import migration_head

M = import_module("migrations.versions.0111_m3_delivery_review")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_one_exact_profile_allowance_keeps_the_entire_previous_graph() -> None:
    assert migration_head() == "0115_m3_review_plan_inputs"
    assert M.revision == "0111_m3_delivery_review"
    assert M.down_revision == "0110_m3_file_composition" and len(M.revision) <= 32
    before, after = M.original_body(), M.updated_body()
    assert before == M.BASE.updated_bodies()[M.FUNCTION]
    assert after.count("gridcrew.task.agent.delivery.v5") == 1
    assert after.replace(M.NEW_PROFILE, M.OLD_PROFILE, 1) == before


@pytest.mark.parametrize("down", [False, True])
def test_migration_only_replaces_two_guarded_functions_without_business_mutations(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (M.downgrade if down else M.upgrade)()
    before, after = M.original_bodies(), M.updated_bodies()
    assert statements == ([M.DOWNGRADE_GUARD] if down else []) + [
        HELPER.replacement_sql(
            name, after[name] if down else before[name], before[name] if down else after[name]
        )
        for name in (reversed(before) if down else before)
    ]
    assert all(
        token not in "\n".join(statements).upper()
        for token in (
            "DELETE ",
            "UPDATE PUBLIC.",
            "ALTER TABLE",
            "GRANT ",
            "REVOKE ",
        )
    )


def test_rollback_preserves_any_existing_new_delivery_history() -> None:
    assert "gridcrew.task.agent.delivery.v5" in M.DOWNGRADE_GUARD
    assert "public.activity_operations" in M.DOWNGRADE_GUARD
    assert "USING ERRCODE='23514'" in M.DOWNGRADE_GUARD
    assert "platform_source,version}'='6'" in M.DOWNGRADE_GUARD


def test_new_frozen_template_profiles_keep_every_prior_profile_byte() -> None:
    assert json.loads(M.V6_PROFILES_JSON) == {
        r.key: {
            "name": r.name,
            "items": list(r.responsibilities),
            "blueprint": template_blueprint(r).model_dump(mode="json"),
        }
        for r in platform_position_templates(version=6)
    }
    before, after = M.original_template_body(), M.updated_template_body()
    addition = (
        "    profiles_v6 jsonb := $profilesv6$" + M.V6_PROFILES_JSON + "$profilesv6$::jsonb;\n"
    )
    assert after.replace(addition, "", 1).replace(M.NEW_SELECTION, M.OLD_SELECTION, 1) == before
    for version in (1, 2, 3, 4, 5):
        assert all(r.checksum in after for r in platform_position_templates(version=version))
