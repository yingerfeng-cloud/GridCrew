"""Complete prepared read graph; construction is forbidden from opening external connections."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_comparisons import CurrentEvaluationComparisonReader
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.model_cost_collection import ClosedTaskTestCosts
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_persistence.employee_publications import SqlEmployeePublications
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_results import SqlEvaluationResults
from gridcrew_worker_agent.employee_publication import _employee_publication_activities
from gridcrew_worker_agent.evaluation import _evaluation_activities
from gridcrew_worker_agent.evaluation_results import evaluation_results
from gridcrew_worker_agent.reference_evaluation import prepared_reference_evaluation_results
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize("enabled", [False, None, 1, "true"])
def test_prepared_evaluation_is_closed_before_composing_or_loading_any_sources(
    enabled: Any,
) -> None:
    with pytest.raises(InvalidMutation, match="disabled"):
        prepared_reference_evaluation_results(None, None, None, enabled=enabled)  # type: ignore[arg-type]


@pytest.mark.parametrize("usage_based", [False, True])
async def test_same_result_authority_uses_one_profile_through_all_independent_source_branches(
    monkeypatch: pytest.MonkeyPatch, usage_based: bool
) -> None:
    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    forbidden = Mock(side_effect=AssertionError("Read composition cannot connect or resolve keys"))
    monkeypatch.setattr(engine.sync_engine, "connect", forbidden)
    monkeypatch.setattr(ModelTargetInventory, "resolve_credential", forbidden)
    monkeypatch.setattr(HttpModelTransport, "exchange", forbidden)
    counters = HistoricalChatCounters(())
    try:
        service = (
            prepared_reference_evaluation_results(
                generated_settings(),
                engine,
                cast(Client, object()),
                counters=counters,
                enabled=True,
            )
            if usage_based
            else evaluation_results(
                generated_settings(), engine, cast(Client, object()), counters=counters
            )
        )
        assert isinstance(service._store, SqlEvaluationResults)
        judge = service._adjudications
        assert judge._allow_usage_based is usage_based
        assert judge._current_rules().uses_observed_usage is usage_based
        if not usage_based:
            assert judge._current_rules is pinned_evaluation_rules
        assert isinstance(judge._contents, SqlEvaluationContentSources)
        decisions = judge._contents._inventory._decisions
        requests = judge._journals._requests  # type: ignore[attr-defined]
        journal_decisions = requests._contents._inventory._decisions
        for branch in (decisions, journal_decisions):
            assert isinstance(branch, SqlEvaluationDecisionSources)
            assert branch._estimated_inputs_enabled is usage_based
            messages = branch._message_sources
            assert isinstance(messages, SqlEvaluationMessageSources)
            assert messages._estimated_inputs_enabled is usage_based
            assert (messages._reference_composer is not None) is usage_based
            assert not messages._composer._compact_schema_annotations
            if messages._reference_composer is not None:
                assert messages._reference_composer._compact_schema_annotations
        models = (decisions._models, judge._costs._models, journal_decisions._models)  # type: ignore[attr-defined]
        for reader in models:
            assert isinstance(reader, SqlEvaluationModelSources)
            assert reader._counters is counters and reader._observe_input_boundaries
            assert reader._estimated_inputs_enabled is usage_based
            assert (reader._estimated_encoder is not None) is usage_based
            assert (reader._input_estimator is not None) is usage_based
            assert (reader._rejection_classifier is not None) is usage_based
        assert judge._costs._test_costs_enabled is usage_based  # type: ignore[attr-defined]
        assert (judge._costs._reference_prices is not None) is usage_based  # type: ignore[attr-defined]
        assert service._access.queries is judge._native._queries
        forbidden.assert_not_called()
    finally:
        await engine.dispose()


async def test_actual_prepared_evaluation_and_publication_activities_use_matching_rules() -> None:
    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    counters = HistoricalChatCounters(())
    try:
        evaluation = _evaluation_activities(
            generated_settings(),
            engine,
            cast(Client, object()),
            counters=counters,
            usage_based=True,
            closed_task_costs=SimpleNamespace(
                collect=AsyncMock(return_value=ClosedTaskTestCosts(True))
            ),
        )
        publication = _employee_publication_activities(
            generated_settings(),
            engine,
            cast(Client, object()),
            counters=counters,
            usage_based=True,
        )
        assert evaluation.service.authority.current_rules().uses_observed_usage
        assert evaluation.service.results._adjudications._allow_usage_based
        assert publication.service._allow_usage_based
        assert isinstance(publication.service.reader, CurrentEvaluationComparisonReader)
        results = publication.service.reader.queries.results
        assert results is not None and results._adjudications._allow_usage_based
        assert publication.service.funding._test_costs_enabled
        assert isinstance(publication.service.store, SqlEmployeePublications)
        assert publication.service.store._allow_usage_based
    finally:
        await engine.dispose()
