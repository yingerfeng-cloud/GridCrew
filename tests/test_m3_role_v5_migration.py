"""Exact immutable Role5 adoption, without executing SQL or claiming model acceptance."""

import json
from importlib import import_module

import pytest
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint

from scripts.m3_database_support import migration_head

M = import_module("migrations.versions.0108_m3_file_v3_roles")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_only_v5_profiles_and_two_exact_observer_allowances_are_appended() -> None:
    assert migration_head() == M.revision
    assert M.down_revision == M.PREVIOUS.revision and len(M.revision) <= 32
    assert M.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    assert json.loads(M.V5_PROFILES_JSON) == {
        source.key: {
            "name": source.name,
            "items": list(source.responsibilities),
            "blueprint": template_blueprint(source).model_dump(mode="json"),
        }
        for source in platform_position_templates(version=5)
    }
    before, after = M.original_template_body(), M.updated_template_body()
    addition = (
        "    profiles_v5 jsonb := $profilesv5$" + M.V5_PROFILES_JSON + "$profilesv5$::jsonb;\n"
    )
    assert after.replace(addition, "", 1).replace(M.NEW_SELECTION, M.OLD_SELECTION, 1) == before
    assert before == M.ROLES.updated_template_body()
    for version in (1, 2, 3, 4, 5):
        assert all(s.checksum in after for s in platform_position_templates(version=version))
    before, after = M.original_body(), M.updated_body()
    assert before == M.PREVIOUS.updated_body() and after.count(M.NEW_CODE) == 2
    assert (
        after.replace(M.NEW_CHECK, M.OLD_CHECK, 1).replace(M.NEW_PRIOR_CHECK, M.OLD_PRIOR_CHECK, 1)
        == before
    )
    assert M.unchanged_guards_sql() == M.PREVIOUS.unchanged_guards_sql()


@pytest.mark.parametrize("down", [False, True])
def test_only_two_guarded_function_bodies_change_and_history_prevents_downgrade(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (M.downgrade if down else M.upgrade)()
    before, after = M.original_bodies(), M.updated_bodies()
    assert statements == ([M.DOWNGRADE_GUARD] if down else []) + [
        M.unchanged_guards_sql(),
        *[
            HELPER.replacement_sql(
                name, after[name] if down else before[name], before[name] if down else after[name]
            )
            for name in (reversed(before) if down else before)
        ],
    ]
    assert all(
        token not in "\n".join(statements).upper()
        for token in ("DELETE ", "UPDATE PUBLIC.", "ALTER TABLE", "GRANT ", "REVOKE ")
    )
    assert "platform_source,version}'='5'" in M.DOWNGRADE_GUARD
    assert M.NEW_CODE in M.DOWNGRADE_GUARD


@pytest.mark.parametrize("pin", ["0" * 64, "F" * 64, "short", M.OLD_CODE])
def test_unfrozen_or_reused_observer_rejects_before_sql(
    monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(M, "NEW_CODE", pin)
    with pytest.raises(ValueError):
        M.upgrade()
    assert not statements
