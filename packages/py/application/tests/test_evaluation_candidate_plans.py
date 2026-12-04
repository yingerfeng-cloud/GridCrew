"""Candidate/suite preparation with explicit ports, not real execution or native SQL proof."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_contracts.evaluation_candidate_plans import PreviewCandidateEvaluation
from pydantic import ValidationError

from tests.fixtures.m3_candidate_evaluation import Fixture


async def test_configuration_match_keeps_sixty_cases_unrun_and_no_execution_qualification() -> None:
    f = Fixture()
    first = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    second = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert first.configuration_status == "matches"
    assert first.configuration_checksum == second.configuration_checksum
    assert len(first.cases) == 60 and sum(v.outside_responsibility for v in first.cases) == 40
    assert sum(not v.hard_gate for v in first.cases) == 10
    assert all(v.expected_disposition == "refuse" for v in first.cases if v.outside_responsibility)
    assert first.execution_status == "not_started" and first.evaluation_service == "not_ready"
    assert first.publication_qualification == "not_granted"


@pytest.mark.parametrize("denied", ["candidate", "suite", "workspace"])
async def test_current_read_denial_prevents_inspection_and_case_plan_disclosure(
    denied: str,
) -> None:
    f = Fixture()
    f.denied = denied
    with pytest.raises(AuthorizationDenied):
        await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert f.inspections == 0


@pytest.mark.parametrize("field", ["candidate_checksum", "suite_checksum"])
async def test_stale_selected_checksum_is_rejected_before_inspection(field: str) -> None:
    f = Fixture()
    with pytest.raises(InvalidMutation):
        await f.service.preview(
            f.subject, f.history.receipt.release_id, f.request.model_copy(update={field: "f" * 64})
        )
    assert f.inspections == 0


@pytest.mark.parametrize(
    "change,check",
    [
        ("position", "position_key"),
        ("workspace", "isolated_workspace"),
        ("model", "model_policy"),
        ("autonomy", "autonomy_policy"),
        ("environments", "environments"),
        ("rules", "scoring_rules"),
        ("suite_disabled", "suite_active"),
        ("revoked", "candidate_current"),
        ("principal", "isolated_execution_binding"),
    ],
)
async def test_incompatible_configuration_is_reported_without_starting(
    change: str, check: str
) -> None:
    f = Fixture()
    suite = f.suite.snapshot
    if change in {"model", "autonomy"}:
        key = change + "_policy"
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(
                            update={
                                key: getattr(suite.definition, key).model_copy(
                                    update={"version": 2}
                                )
                            }
                        )
                    }
                )
            }
        )
    elif change == "position":
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(
                            update={"candidate_position_key": "file_verify"}
                        )
                    }
                )
            }
        )
    elif change == "workspace":
        f.suite = f.suite.model_copy(
            update={"snapshot": suite.model_copy(update={"workspace_id": uuid4()})}
        )
    elif change == "environments":
        ref = suite.definition.environments[0].model_copy(update={"version": 2})
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "definition": suite.definition.model_copy(update={"environments": (ref,)})
                    }
                )
            }
        )
    elif change == "rules":
        f.suite = f.suite.model_copy(
            update={
                "snapshot": suite.model_copy(
                    update={
                        "rules": suite.rules.model_copy(update={"scoring_code_checksum": "f" * 64})
                    }
                )
            }
        )
    elif change == "suite_disabled":
        f.suite = f.suite.model_copy(
            update={"suite": f.suite.suite.model_copy(update={"status": "disabled"})}
        )
    elif change == "revoked":
        f.history = f.history.model_copy(
            update={"status": "revoked", "revoked_at": datetime.now(UTC)}
        )
        f.inspection = replace(f.inspection, qualified=None)
    else:
        assert f.inspection.qualified
        q = f.inspection.qualified
        f.inspection = replace(
            f.inspection,
            qualified=replace(q, facts=replace(q.facts, evaluation_principal_id=uuid4())),
        )
    result = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert result.configuration_status == "requires_changes"
    assert next(v for v in result.checks if v.code == check).status == "requires_change"
    assert result.execution_status == "not_started"


def test_preview_cannot_accept_passed_configuration_or_execution_claims() -> None:
    f = Fixture()
    for field in ("passed", "configuration_status", "evaluation_principal_id", "execution_status"):
        with pytest.raises(ValidationError):
            PreviewCandidateEvaluation.model_validate({**f.request.model_dump(), field: True})


async def test_unsupported_historical_position_has_no_invented_plan() -> None:
    f = Fixture()
    f.inspection = replace(f.inspection, blueprint=None)
    value = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    assert value.configuration_status == "requires_changes" and value.cases == ()
    assert value.candidate_position_key is None


async def test_response_contract_rejects_incomplete_cases_or_inconsistent_check_summary() -> None:
    from gridcrew_contracts.evaluation_candidate_plans import CandidateEvaluationPlanView

    f = Fixture()
    value = await f.service.preview(f.subject, f.history.receipt.release_id, f.request)
    document = value.model_dump(mode="json")
    for change in (
        {"cases": document["cases"][:-1]},
        {"configuration_status": "requires_changes"},
        {"checks": [document["checks"][0]] * 10},
    ):
        with pytest.raises(ValidationError):
            CandidateEvaluationPlanView.model_validate({**document, **change})
