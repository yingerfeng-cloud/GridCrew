"""Offline DDL/source boundaries; PostgreSQL integration is separately required."""

import json
from importlib import import_module

import pytest
from gridcrew_application.evaluation_runtime_bindings import (
    REVIEW_CLAIM_CASES,
    REVIEW_CLAIM_CHECKSUM,
    runtime_binding_pin,
)

M = import_module("migrations.versions.0112_m3_review_claim_sources")
H = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_only_three_source_guards_change_in_the_original_function() -> None:
    old, new = M.original_body(), M.updated_body()
    restored = (
        new.replace(M.SOURCE, M.PREVIOUS.NEW_SOURCE)
        .replace(M.PIN_CHECK, M.PREVIOUS.NEW_PIN_CHECK)
        .replace(M.PROFILE_GUARD, M.PREVIOUS.PROFILE_GUARD)
    )
    assert restored == old
    assert "(r.tenant_id,r.id))<>180" in new
    assert "jsonb_array_length(r.snapshot->'cases') IS DISTINCT FROM 60" in new
    assert "gridcrew_evaluation_task_manifest(r.snapshot,c,expected_refs" in new
    assert M.down_revision == "0111_m3_delivery_review"


def test_sql_profile_and_work_product_match_the_server_source_mapping() -> None:
    assert json.loads(M.PROFILE_PIN) == runtime_binding_pin(version=2).model_dump(mode="json")
    assert set(M.CLAIM_CASES.replace("'", "").split(",")) == set(REVIEW_CLAIM_CASES)
    assert json.loads(M.CLAIM_SOURCE) == [
        {"fixture_key": "delivery.claim", "version": 1, "checksum": REVIEW_CLAIM_CHECKSUM}
    ]
    assert M.PREVIOUS.PROFILE_PIN in M.PROFILE_GUARD
    assert "pin->>'checksum' IS DISTINCT FROM wanted->>'checksum'" in M.PIN_CHECK


@pytest.mark.parametrize("downgrade", [False, True])
def test_exact_body_replacement_and_new_history_guard(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    commands: list[str] = []
    monkeypatch.setattr(H, "_execute", commands.append)
    if downgrade:
        M.downgrade()
        assert commands.pop(0) == M.DOWNGRADE_GUARD
    else:
        M.upgrade()
    before, after = (
        (M.updated_body(), M.original_body())
        if downgrade
        else (M.original_body(), M.updated_body())
    )
    assert commands == [H.replacement_sql(M.FUNCTION, before, after)]
    assert "original IS DISTINCT FROM $before$" in commands[0]
    assert "DROP FUNCTION" not in commands[0] and "DISABLE TRIGGER" not in commands[0]
