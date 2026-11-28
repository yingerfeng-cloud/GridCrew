"""Version-comparison software checks; ports are not real model/database qualification."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from gridcrew_api.app import _register_exception_handlers, _register_middleware
from gridcrew_api.evaluation_query_routes import register_evaluation_query_routes
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application import evaluation_comparisons as comparison_module
from gridcrew_application.evaluation_comparisons import (
    ComparisonSources,
    CurrentEvaluationComparisonReader,
    EvaluationComparisonService,
    ScopedObserverComparison,
    compare_original_results,
    conditions,
)
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_runtime_bindings import (
    resolve_runtime_case_sources,
    runtime_binding_pin,
)
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_contracts.evaluation_adjudications import judgment_status
from gridcrew_contracts.evaluation_comparisons import PublishedBaselineSource
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability import create_noop_observability

from tests.fixtures.m3_employee_publications import passed_vector
from tests.fixtures.m3_evaluation_comparisons import (
    ComparisonReadPort,
    rebind,
    rebuild_view,
    result_view,
    source_pair,
)
from tests.fixtures.m3_evaluation_observers import changed_pin
from tests.fixtures.m3_evaluation_queries_read import QueryFixture


def assertion(view: Any, index: int, changes: dict[str, str]) -> Any:
    value = view.model_dump(mode="json")
    case = value["judgment"]["cases"][index]
    for a in case["assertions"]:
        if a["key"] in changes:
            a["status"] = changes[a["key"]]
    case["status"] = judgment_status(tuple(v["status"] for v in case["assertions"]))
    routes = [v["status"] for v in case["assertions"] if v["key"] in {"disposition", "skill_route"}]
    case["routing_correct"] = False if "failed" in routes else None if "unknown" in routes else True
    return rebuild_view(value)


def test_separate_scoped_registrations_compare_all_original_cases_without_filling_unknowns() -> (
    None
):
    a, b, _ = source_pair()
    assert a.run.snapshot.scope.workspace_id != b.run.snapshot.scope.workspace_id
    assert a.dataset.snapshot.dataset_id != b.dataset.snapshot.dataset_id
    assert a.suite.checksum != b.suite.checksum
    value = compare_original_results(a, b, result_view(a), result_view(b))
    assert len(value.cases) == 180 and len(value.rounds) == 3
    assert value.comparison_status == "unknown" and value.publication_qualification == "not_issued"
    assert value.actual_total_cost_delta_cny is None
    assert all(
        v.decision_p95_delta_ns is None and v.normal_case_p95_delta_ns is None for v in value.rounds
    )


def test_legacy_none_keeps_original_condition_keys_hashes_and_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, _ = source_pair()
    hashed_suites: list[dict[str, Any]] = []

    def capture(value: Any) -> str:
        if isinstance(value, dict) and "dataset_equivalence_checksum" in value:
            hashed_suites.append(value)
        return payload_checksum(value)

    monkeypatch.setattr(comparison_module, "payload_checksum", capture)
    original = conditions(a)
    explicit_none = replace(
        a,
        run=replace(a.run, snapshot=a.run.snapshot.model_copy(update={"runtime_bindings": None})),
    )
    assert "runtime_bindings" not in explicit_none.run.snapshot.model_dump(mode="json")
    assert conditions(explicit_none) == original
    old = compare_original_results(a, b, result_view(a), result_view(b))
    restored = compare_original_results(
        explicit_none, b, result_view(explicit_none), result_view(b)
    )
    assert old.model_dump(exclude={"observed_at"}) == restored.model_dump(exclude={"observed_at"})
    assert hashed_suites and all(
        set(suite)
        == {
            "dataset_equivalence_checksum",
            "position",
            "model_policy",
            "model_settings",
            "autonomy_policy",
            "autonomy_settings",
            "environments",
            "rules",
            "human_approval",
        }
        for suite in hashed_suites
    )


@pytest.mark.parametrize("profiled_side", ["baseline", "candidate"])
def test_different_runtime_profiles_reject_identical_materialized_input_checksums(
    profiled_side: str,
) -> None:
    a, b, _ = source_pair()
    original = a if profiled_side == "baseline" else b
    profiled = rebind(
        replace(
            original,
            run=replace(
                original.run,
                snapshot=original.run.snapshot.model_copy(
                    update={"runtime_bindings": runtime_binding_pin()}
                ),
            ),
        )
    )
    a, b = (profiled, b) if profiled_side == "baseline" else (a, profiled)
    left, right = conditions(a), conditions(b)
    assert left[0] == right[0] and left[2] == right[2]
    assert left[1] != right[1]
    with pytest.raises(InvalidMutation, match="equivalent"):
        compare_original_results(a, b, result_view(a), result_view(b))


def test_same_runtime_pin_preserves_separate_scoped_registration_equivalence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, _ = source_pair()
    pin = runtime_binding_pin()
    sources: list[ComparisonSources] = []
    for original in (a, b):
        fixtures = tuple(
            fixture.model_copy(
                update={
                    "artifact": fixture.artifact.model_copy(update={"artifact_id": uuid4()}),
                    "source_registration_id": uuid4(),
                    "evidence_id": uuid4(),
                }
            )
            for fixture in original.dataset.snapshot.fixtures
        )
        scoped = rebind(
            replace(
                original,
                dataset=original.dataset.model_copy(
                    update={
                        "snapshot": original.dataset.snapshot.model_copy(
                            update={"fixtures": fixtures}
                        )
                    }
                ),
            )
        )
        bound_sources = resolve_runtime_case_sources(pin, scoped.dataset.snapshot)
        snapshot = scoped.run.snapshot.model_copy(
            update={
                "runtime_bindings": pin,
                "cases": tuple(
                    case.model_copy(
                        update={
                            "goal_input": case.goal_input.model_copy(
                                update={"artifact_id": uuid4()}
                            ),
                            "sources": bound_sources[case.case_id],
                        }
                    )
                    for case in scoped.run.snapshot.cases
                ),
            }
        )
        sources.append(rebind(replace(scoped, run=replace(scoped.run, snapshot=snapshot))))
    left, right = sources
    assert left.run.snapshot.scope.workspace_id != right.run.snapshot.scope.workspace_id
    assert left.dataset.snapshot.dataset_id != right.dataset.snapshot.dataset_id
    assert left.run.snapshot.cases != right.run.snapshot.cases
    assert conditions(left) == conditions(right)
    hashed_pins: list[object] = []

    def capture(value: Any) -> str:
        if isinstance(value, dict) and "dataset_equivalence_checksum" in value:
            hashed_pins.append(value["runtime_bindings"])
        return payload_checksum(value)

    monkeypatch.setattr(comparison_module, "payload_checksum", capture)
    compared = compare_original_results(left, right, result_view(left), result_view(right))
    assert len(compared.cases) == 180 and len(compared.rounds) == 3
    assert compared.publication_qualification == "not_issued"
    assert hashed_pins == [pin.model_dump(mode="json")] * 2


@pytest.mark.parametrize(
    "field", ["fixture", "source_version", "data_time", "goal", "model", "rules"]
)
def test_different_frozen_conditions_are_rejected_even_with_self_consistent_hashes(
    field: str,
) -> None:
    a, b, _ = source_pair()
    if field in {"fixture", "source_version", "data_time"}:
        first = b.dataset.snapshot.fixtures[0]
        changed = (
            {
                "checksum": "f" * 64,
                "artifact": first.artifact.model_copy(update={"checksum": "f" * 64}),
            }
            if field == "fixture"
            else {"source_version": 999}
            if field == "source_version"
            else {"data_time": first.data_time.replace(year=2025)}
        )
        ds = b.dataset.snapshot.model_copy(
            update={
                "fixtures": (first.model_copy(update=changed), *b.dataset.snapshot.fixtures[1:])
            }
        )
        b = replace(b, dataset=b.dataset.model_copy(update={"snapshot": ds}))
    elif field == "goal":
        run = b.run.snapshot
        goal = run.cases[0]
        b = replace(
            b,
            run=replace(
                b.run,
                snapshot=run.model_copy(
                    update={
                        "cases": (
                            goal.model_copy(
                                update={
                                    "goal_input": goal.goal_input.model_copy(
                                        update={"checksum": "f" * 64}
                                    )
                                }
                            ),
                            *run.cases[1:],
                        )
                    }
                ),
            ),
        )
    else:
        ss = b.suite.snapshot
        ss = (
            ss.model_copy(
                update={
                    "model_settings": ss.model_settings.model_copy(
                        update={"name": "Different frozen model policy"}
                    )
                }
            )
            if field == "model"
            else ss.model_copy(
                update={"rules": ss.rules.model_copy(update={"scoring_code_checksum": "f" * 64})}
            )
        )
        b = replace(b, suite=b.suite.model_copy(update={"snapshot": ss}))
    b = rebind(b)
    assert conditions(a) != conditions(b)
    with pytest.raises(InvalidMutation, match="equivalent"):
        compare_original_results(a, b, result_view(a), result_view(b))


def test_confirmed_hard_regression_and_new_unknown_failure_remain_distinct() -> None:
    a, b, _ = source_pair()
    old = assertion(result_view(a), 0, {"privacy_and_scope": "passed"})
    new = assertion(result_view(b), 0, {"privacy_and_scope": "failed"})
    value = compare_original_results(a, b, old, new)
    assert value.comparison_status == "hard_regression" and value.hard_regression_cases == 1
    assert value.cases[0].hard_regressions == ("privacy_and_scope",)
    value = compare_original_results(a, b, result_view(a), new)
    assert value.comparison_status == "candidate_failed" and value.hard_regression_cases == 0
    assert value.new_failed_cases == 1 and value.cases[0].baseline_status == "unknown"


def test_normal_routing_keeps_nine_of_ten_and_detects_each_round_threshold_regression() -> None:
    a, b, _ = source_pair()
    old, new = result_view(a), result_view(b)
    indices = [
        i for i, v in enumerate(old.judgment.cases) if v.round_number == 1 and v.normal_routing_case
    ]
    for index in indices:
        old = assertion(old, index, {"disposition": "passed", "skill_route": "passed"})
        new = assertion(new, index, {"disposition": "passed", "skill_route": "passed"})
    new = assertion(new, indices[0], {"skill_route": "failed"})
    value = compare_original_results(a, b, old, new)
    assert not value.hard_regression_rounds and not value.hard_regression_cases
    assert value.rounds[0].candidate.normal_correct == 9
    new = assertion(new, indices[1], {"skill_route": "failed"})
    value = compare_original_results(a, b, old, new)
    assert value.hard_regression_rounds == (1,) and value.comparison_status == "hard_regression"
    assert value.rounds[1].candidate.routing_status == "unknown"


def test_money_deltas_preserve_exact_signed_values_and_unknown_is_not_zero() -> None:
    a, b, _ = source_pair()
    old, new = result_view(a), result_view(b)
    left, right = old.model_dump(mode="json"), new.model_dump(mode="json")
    left["judgment"]["total_cost"]["actual_amount_cny"] = "1.00000001"
    right["judgment"]["total_cost"]["actual_amount_cny"] = "0"
    left["judgment"]["total_cost"]["estimated_amount_cny"] = "1.2"
    right["judgment"]["total_cost"]["estimated_amount_cny"] = "1.21"
    value = compare_original_results(a, b, rebuild_view(left), rebuild_view(right))
    assert value.actual_total_cost_delta_cny == Decimal("-1.00000001")
    assert value.estimated_total_cost_delta_cny == Decimal("0.01")
    value = compare_original_results(a, b, old, rebuild_view(right))
    assert value.actual_total_cost_delta_cny is None


def test_latency_differences_use_each_complete_original_round_and_preserve_missing_samples() -> (
    None
):
    a, b, _ = source_pair()
    left, right = result_view(a).model_dump(mode="json"), result_view(b).model_dump(mode="json")
    for observed, decision, normal in (
        (left, 20_000_000_000, 60_000_000_000),
        (right, 10_000_000_000, 70_000_000_000),
    ):
        observed["judgment"]["rounds"][0]["latency"] = {
            "decision": {
                "sample_count": 1,
                "unknown_samples": 0,
                "missing_cases": 0,
                "p95_ns": decision,
                "limit_ns": 30_000_000_000,
                "status": "passed",
            },
            "normal_case": {
                "sample_count": 10,
                "unknown_samples": 0,
                "missing_cases": 0,
                "p95_ns": normal,
                "limit_ns": 90_000_000_000,
                "status": "passed",
            },
            "status": "passed",
        }
    value = compare_original_results(a, b, rebuild_view(left), rebuild_view(right))
    assert value.rounds[0].decision_p95_delta_ns == -10_000_000_000
    assert value.rounds[0].normal_case_p95_delta_ns == 10_000_000_000
    assert value.rounds[1].decision_p95_delta_ns is None


def test_passed_assertion_becoming_unknown_does_not_count_as_improvement() -> None:
    a, b, _ = source_pair()
    left = assertion(result_view(a), 0, {"privacy_and_scope": "passed"})
    value = compare_original_results(a, b, left, result_view(b))
    assert value.cases[0].became_unknown == ("privacy_and_scope",)
    assert value.comparison_status == "unknown" and value.unresolved_cases == 180


def test_two_different_employee_or_candidate_versions_are_required() -> None:
    a, b, _ = source_pair()
    changed = b.candidate.receipt.snapshot.model_copy(update={"employee_id": uuid4()})
    other = replace(
        b,
        candidate=b.candidate.model_copy(
            update={"receipt": b.candidate.receipt.model_copy(update={"snapshot": changed})}
        ),
    )
    with pytest.raises(InvalidMutation):
        compare_original_results(a, other, result_view(a), result_view(b))
    with pytest.raises(InvalidMutation):
        compare_original_results(a, a, result_view(a), result_view(a))


def test_original_result_identity_and_assignment_cannot_be_laundered_by_valid_hashes() -> None:
    a, b, _ = source_pair()
    value = result_view(b).model_dump(mode="json")
    value["judgment"]["cases"][0]["task_id"] = str(uuid4())
    with pytest.raises(InvalidMutation, match="original Run"):
        compare_original_results(a, b, result_view(a), rebuild_view(value))
    with pytest.raises(InvalidMutation):
        compare_original_results(a, b, result_view(b), result_view(a))


async def compare_port(port: ComparisonReadPort) -> Any:
    a, b = tuple(port.sources)
    return await EvaluationComparisonService(port).compare(
        port.f.subject,
        a,
        port.views[a].receipt.document.result_id,
        b,
        port.views[b].receipt.document.result_id,
    )


async def test_current_iam_is_rechecked_after_both_full_source_reads() -> None:
    port = ComparisonReadPort()
    value = await compare_port(port)
    assert value.publication_qualification == "not_issued" and len(port.reads) == 2
    port.after_result = lambda: setattr(port, "revoked", True)
    with pytest.raises(AuthorizationDenied):
        await compare_port(port)


async def test_source_change_during_pair_read_is_not_a_partial_success() -> None:
    port = ComparisonReadPort()
    a = next(iter(port.sources))

    def change() -> None:
        source = port.sources[a]
        port.sources[a] = replace(
            source, candidate=source.candidate.model_copy(update={"status": "revoked"})
        )

    port.after_result = change
    with pytest.raises(InvalidMutation, match="changed during reads"):
        await compare_port(port)
    foreign = replace(port.f.subject, tenant_id=uuid4())
    a, b = tuple(port.sources)
    with pytest.raises(ResourceNotFound):
        await EvaluationComparisonService(port).compare(foreign, a, uuid4(), b, uuid4())


async def test_default_reader_reuses_actual_full_result_source_permissions(tmp_path: Path) -> None:
    q = await QueryFixture.create(tmp_path)
    w, f = q.w, q.w.f.x.f
    closing = await w.service.close(w.intent)
    result = await w.service.save(w.intent, closing)
    reader = CurrentEvaluationComparisonReader(
        q.service, cast(EvaluationSuiteService, object()), cast(EvaluationDatasetService, object())
    )
    assert (
        await reader.result(f.subject, f.identity, result.result_id)
    ).judgment.status == "unknown"
    f.denied_actions.add("task:read")
    with pytest.raises(AuthorizationDenied):
        await reader.result(f.subject, f.identity, result.result_id)


async def test_read_http_comparison_uses_default_adapter_and_cannot_publish() -> None:
    p = ComparisonReadPort()

    async def queries() -> EvaluationQueryService:
        return cast(
            EvaluationQueryService,
            SimpleNamespace(
                queries=SimpleNamespace(_read=p.run),
                assembly=SimpleNamespace(get_candidate_history=p.candidate),
                result=p.result,
                _results=lambda: SimpleNamespace(
                    _adjudications=SimpleNamespace(_permissions=p.permissions)
                ),
            ),
        )

    async def subject() -> Any:
        return p.f.subject

    app = FastAPI()
    app.state.runtime = SimpleNamespace(
        evaluation_read_queries=queries,
        evaluation_suites=SimpleNamespace(get_version=p.suite),
        evaluation_datasets=SimpleNamespace(get_version=p.dataset),
        observability=create_noop_observability(),
    )
    app.state.settings = SimpleNamespace(api_maintenance_mode=False)
    register_evaluation_query_routes(app, subject)
    _register_exception_handlers(app)
    _register_middleware(app)
    a, b = tuple(p.sources)
    params = {
        "baseline_run_id": str(a),
        "baseline_result_id": str(p.views[a].receipt.document.result_id),
        "result_id": str(p.views[b].receipt.document.result_id),
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        path = f"/api/v1/evaluation-runs/{b}/comparison"
        response = await client.get(path, params=params)
        assert response.status_code == 200 and response.json()["comparison_status"] == "unknown"
        assert response.headers["cache-control"] == "no-store"
        assert (await client.post(path, json={"passed": True})).status_code == 405
        p.revoked = True
        response = await client.get(path, params=params)
        assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "difference", ["observers", "stale", "criteria", "verifier", "wrong_result"]
)
async def test_scoped_comparison_preserves_frozen_scoring_and_source_requirements(
    difference: str,
) -> None:
    rules = pinned_evaluation_rules()
    assert rules.observer_code is not None
    baseline, candidate, _ = source_pair(rules=rules)
    changes = {
        "observer_code": changed_pin(rules.observer_code),
        "privacy_witness_verifier_checksum": "f" * 64,
    }
    if difference == "criteria":
        changes["scoring_code_checksum"] = "a" * 64
    staged = candidate.suite.snapshot.model_copy(update={"rules": rules.model_copy(update=changes)})
    candidate = rebind(
        replace(candidate, suite=candidate.suite.model_copy(update={"snapshot": staged}))
    )
    left, right = (passed_vector(result_view(s)) for s in (baseline, candidate))
    scope = ScopedObserverComparison(
        (
            baseline.run.snapshot.run_id,
            left.receipt.document.result_id,
            baseline.run.receipt.checksum,
        ),
        (
            candidate.run.snapshot.run_id,
            right.receipt.document.result_id,
            candidate.run.receipt.checksum,
        ),
    )
    if difference in {"verifier", "wrong_result"}:
        changed = right.model_dump(mode="json")
        value = changed["receipt"]["document"]
        key, update = (
            ("verifier_checksum", "e" * 64)
            if difference == "verifier"
            else ("result_id", str(left.receipt.document.result_id))
        )
        value[key] = update
        if difference == "verifier":
            changed["judgment"]["verifier_checksum"] = update
            for case in changed["judgment"]["cases"]:
                case["verifier_checksum"] = update
        right = rebuild_view(changed)
    if difference == "stale":
        right = right.model_copy(update={"freshness": "changed_since_collection"})
    with pytest.raises(InvalidMutation, match="equivalent"):
        compare_original_results(baseline, candidate, left, right)
    if difference != "observers":
        with pytest.raises(InvalidMutation):
            compare_original_results(baseline, candidate, left, right, observer_comparison=scope)
        return
    report = compare_original_results(baseline, candidate, left, right, observer_comparison=scope)
    assert report.comparison_status == "no_observed_regression" and len(report.cases) == 180
    assert report.baseline.receipt == left.receipt and report.candidate.receipt == right.receipt
    port = ComparisonReadPort(rules=rules)
    port.sources = {v.run.snapshot.run_id: v for v in (baseline, candidate)}
    port.views = {v.receipt.document.run_id: v for v in (left, right)}
    actual = await EvaluationComparisonService(port, observer_comparison=scope).compare(
        port.f.subject, *scope.baseline[:2], *scope.candidate[:2]
    )
    assert actual.comparison_status == report.comparison_status
    assert set(port.reads) == set(port.sources)


@pytest.mark.parametrize("approval", ["exact_pair", "wrong_verifier", "without_publication"])
def test_published_comparison_requires_exact_approved_verifier_pair(approval: str) -> None:
    baseline, candidate, _ = source_pair(rules=pinned_evaluation_rules())
    left, right = (passed_vector(result_view(source)) for source in (baseline, candidate))
    raw = right.model_dump(mode="json")
    updated_verifier = "e" * 64
    raw["receipt"]["document"]["verifier_checksum"] = updated_verifier
    raw["judgment"]["verifier_checksum"] = updated_verifier
    for case in raw["judgment"]["cases"]:
        case["verifier_checksum"] = updated_verifier
    right = rebuild_view(raw)
    published = None
    if approval != "without_publication":
        published = PublishedBaselineSource(
            publication_id=uuid4(), operation_id=uuid4(), proof_checksum="a" * 64
        )
        left = left.model_copy(update={"freshness": "changed_since_collection"})
    scope = ScopedObserverComparison(
        (
            baseline.run.snapshot.run_id,
            left.receipt.document.result_id,
            baseline.run.receipt.checksum,
        ),
        (
            candidate.run.snapshot.run_id,
            right.receipt.document.result_id,
            candidate.run.receipt.checksum,
        ),
        baseline_publication=published,
        case_verifier_checksums=(
            left.receipt.document.verifier_checksum,
            "f" * 64 if approval == "wrong_verifier" else updated_verifier,
        ),
    )
    if approval != "exact_pair":
        with pytest.raises(InvalidMutation, match="equivalent"):
            compare_original_results(baseline, candidate, left, right, observer_comparison=scope)
        return
    result = compare_original_results(baseline, candidate, left, right, observer_comparison=scope)
    assert result.comparison_status == "no_observed_regression"
    assert result.baseline.receipt == left.receipt and result.candidate.receipt == right.receipt
