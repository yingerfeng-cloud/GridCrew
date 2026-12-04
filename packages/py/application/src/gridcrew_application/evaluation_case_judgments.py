"""Deterministic partial judgments from original sources, without model self-scoring.

Assertions lacking an independent observation remain unknown. Stored bytes alone
cannot replace an exact-profile chat recount or whole-chain privacy proof.
No synthetic SoftwareCaseObservation is constructed here.
"""

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from importlib.resources import files
from typing import cast

from gridcrew_contracts.evaluation import CandidateCaseExpectation, canonical_fact
from gridcrew_contracts.evaluation_adjudications import (
    ASSERTION_KEYS,
    USAGE_ASSERTION_KEYS,
    AssertionKey,
    DecisionValidationCounts,
    EvaluationAssertionJudgment,
    EvaluationCaseJudgment,
    JudgmentStatus,
    judgment_status,
)
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaimsSummary
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    EvaluationJournalReconciliation,
)
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    NativePlanFact,
    NativeStepFact,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.evaluation_privacy_sources import EvaluationCasePrivacySources
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import (
    acceptance_contracts,
    acceptance_semantic_catalog_checksum,
)
from gridcrew_application.evaluation_approval_authorizations import approval_authorization_violation
from gridcrew_application.evaluation_case_privacy_references import reference_verified_privacy
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_delivery_authorizations import delivery_authorization_violation
from gridcrew_application.evaluation_history_boundaries import history_boundary_violation
from gridcrew_application.evaluation_history_cognition import observe_history_cognition_contents
from gridcrew_application.evaluation_history_controls import observe_history_control_contents
from gridcrew_application.evaluation_history_deliveries import (
    closed_without_delivery,
    empty_final_history,
    observe_history_delivery_contents,
)
from gridcrew_application.evaluation_history_member_sources import expected_member_claims_verifier
from gridcrew_application.evaluation_history_plans import observe_history_plan_contents
from gridcrew_application.evaluation_history_preparations import (
    observe_history_preparation_contents,
)
from gridcrew_application.evaluation_history_registrations import (
    observe_history_registration_contents,
)
from gridcrew_application.evaluation_history_task_inputs import observe_history_task_input_contents
from gridcrew_application.evaluation_input_rechecks import input_recheck_judgments
from gridcrew_application.evaluation_message_sources import message_reconstruction_verifier_checksum
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_preparation import prepare_candidate_expectations
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import (
    VerifiedPrivacyCase,
    privacy_case_binding,
    privacy_witness_verifier_checksum,
)
from gridcrew_application.evaluation_result_correction import rules_match
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_runtime_bindings import case_fixture_references
from gridcrew_application.evaluation_timings import observe_case_timing
from gridcrew_application.evaluation_tool_authorizations import tool_authorization_violation
from gridcrew_application.evaluation_usage_judgments import (
    known_provider_nonacceptance,
    test_budget_control,
)


@dataclass(frozen=True, slots=True)
class JudgmentJournal:
    """One immutable reconciliation, hashed once for the complete cohort."""

    source: EvaluationJournalReconciliation = field(repr=False)
    checksum: str = field(init=False)

    def __post_init__(self) -> None:
        original = EvaluationJournalReconciliation.model_validate(self.source.model_dump())
        object.__setattr__(self, "source", original)
        object.__setattr__(self, "checksum", payload_checksum(self.source.model_dump(mode="json")))


def decision_validation_counts(
    decisions: EvaluationCaseDecisionSources,
) -> DecisionValidationCounts:
    repair_keys = {
        (v.call_id, v.attempt) for v in decisions.repairs if v.feedback_status == "verified"
    }
    counts = [0, 0, 0, 0]
    for decision in decisions.decisions:
        repaired = (decision.reference.call_id, decision.attempt) in repair_keys
        counts[2 * int(repaired) + int(decision.recheck_result != "checked_candidate")] += 1
    return DecisionValidationCounts(
        before_repair_valid=counts[0],
        before_repair_invalid=counts[1],
        after_repair_valid=counts[2],
        after_repair_invalid=counts[3],
        unresolved=len(decisions.models.unresolved_cognition),
    )


def case_judgment_verifier_checksum(*, usage_based: bool = False) -> str:
    sources = {
        f"{package}/{name}": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest()
        for package, names in (
            (
                "gridcrew_application",
                (
                    "evaluation_case_judgments.py",
                    "evaluation_case_privacy_references.py",
                    "evaluation_usage_judgments.py",
                    "cognitive_returns.py",
                    "evaluation_adjudications.py",
                    "evaluation_rules.py",
                    "evaluation_runtime_bindings.py",
                    "acceptance_decisions.py",
                    "evaluation_timings.py",
                    "evaluation_journal_fences.py",
                    "evaluation_journal_reconciliation.py",
                    "evaluation_input_rechecks.py",
                    "model_context_v5.py",
                    "evaluation_history_boundaries.py",
                    "evaluation_history_deliveries.py",
                    "evaluation_history_preparations.py",
                    "evaluation_history_task_inputs.py",
                    "evaluation_history_controls.py",
                    "evaluation_history_plans.py",
                    "evaluation_history_cognition.py",
                    "evaluation_history_member_claims.py",
                    "evaluation_history_member_sources.py",
                    "evaluation_history_wire.py",
                    "evaluation_privacy_sources.py",
                    "evaluation_privacy_witness.py",
                    "evaluation_run_registrations.py",
                    "evaluation_history_registrations.py",
                    "evaluation_message_sources.py",
                    "authorization_capture.py",
                    "historical_model_authorization.py",
                    "historical_tool_authorization.py",
                    "historical_file_tool_authorization.py",
                    "historical_file_tool_authorization_v2.py",
                    "historical_file_tool_authorization_v3.py",
                    "file_inspection_v2.py",
                    "file_inspection_v3.py",
                    "task_file_tools_v2.py",
                    "task_file_tools_v3.py",
                    "historical_publication_authorization.py",
                    "evaluation_tool_authorizations.py",
                    "historical_approval_authorization.py",
                    "evaluation_approval_authorizations.py",
                    "historical_task_delivery_authorization.py",
                    "evaluation_delivery_authorizations.py",
                    "task_delivery.py",
                    "evaluation_model_egress.py",
                    "model_egress_capture.py",
                    "policy.py",
                    "authorization.py",
                ),
            ),
            (
                "gridcrew_contracts",
                (
                    "evaluation_adjudications.py",
                    "evaluation_privacy_references.py",
                    "evaluation_timings.py",
                    "evaluation_native.py",
                    "approval_authorizations.py",
                    "evaluation_approval_authorizations.py",
                    "evaluation_delivery_authorizations.py",
                    "evaluation_deliveries.py",
                    "evaluation_capabilities.py",
                    "task_delivery.py",
                    "task_delivery_v2.py",
                    "task_delivery_v3.py",
                    "task_delivery_v4.py",
                    "task_delivery_reader.py",
                    "file_inspection_v2.py",
                    "file_inspection_v3.py",
                    "file_tool_dispatches_v2.py",
                    "file_tool_dispatches_v3.py",
                    "task_delivery_authorizations.py",
                    "evaluation_history_boundary.py",
                    "evaluation_history_deliveries.py",
                    "evaluation_history_preparations.py",
                    "evaluation_history_task_inputs.py",
                    "evaluation_history_controls.py",
                    "task_agent_control_completion.py",
                    "task_agent_plan_read.py",
                    "task_agent_cognition.py",
                    "evaluation_history_plans.py",
                    "evaluation_history_cognition.py",
                    "evaluation_run_registrations.py",
                    "evaluation_history_registrations.py",
                    "task_agent_registration.py",
                    "evaluation_preparations.py",
                    "evaluation_history_members.py",
                    "evaluation_history_member_claims.py",
                    "evaluation_history_member_sources.py",
                    "evaluation_privacy_sources.py",
                    "evaluation_privacy_witness.py",
                    "task_agent_preparation_snapshot.py",
                    "task_agent_inputs.py",
                    "task_agent_resume.py",
                    "task_agent_checkpoint.py",
                    "execution.py",
                    "json_values.py",
                    "evaluation_journal_reconciliation.py",
                    "evaluation_journal_fences.py",
                    "service_fences.py",
                    "acceptance_decisions.py",
                    "evaluation_decisions.py",
                    "evaluation_inputs.py",
                    "evaluation_messages.py",
                    "evaluation_models.py",
                    "model_sending.py",
                    "model_authorizations.py",
                    "model_egress.py",
                    "task_agent.py",
                ),
            ),
            (
                "gridcrew_persistence",
                (
                    "task_delivery_authorizations.py",
                    "historical_task_delivery_authorizations.py",
                    "evaluation_delivery_sources.py",
                    "evaluation_delivery_reads.py",
                    "file_content_v2.py",
                    "file_content_v3.py",
                    "file_tool_dispatches_v2.py",
                    "file_tool_dispatches_v3.py",
                    "file_tool_authorizations_v2.py",
                    "file_tool_authorizations_v3.py",
                    "file_tool_results_v2.py",
                    "file_tool_results_v3.py",
                    "file_skill_results_v2.py",
                    "file_skill_results_v3.py",
                    "historical_file_tool_authorizations.py",
                    "task_agent_delivery_publication.py",
                    "task_agent_preparation.py",
                    "task_agent_preparation_facts.py",
                    "evaluation_preparation_sources.py",
                    "evaluation_registration_sources.py",
                    "task_agent_registration.py",
                    "task_agent_controls.py",
                    "task_agent_control_completions.py",
                    "evaluation_control_completions.py",
                    "evaluation_plan_reads.py",
                    "evaluation_cognition.py",
                    "model_call_authority.py",
                    "task_agent_plans.py",
                    "task_agent_plan_reads.py",
                    "task_agent_cognition.py",
                    "task_compensation.py",
                    "task_agent_control_facts.py",
                    "dispatch.py",
                    "evaluation_task_start_sources.py",
                    "task_agent_checkpoints.py",
                ),
            ),
            ("gridcrew_dispatcher", ("main.py",)),
            ("gridcrew_model_gateway", ("rejection.py",)),
            ("gridcrew_tool_gateway", ("file_inspection_v2.py",)),
            ("gridcrew_tool_gateway", ("file_inspection_v3.py",)),
            ("gridcrew_worker_agent", ("cognition.py", "factory.py", "activity_boundary.py")),
            ("gridcrew_temporal_workflows", ("model_execution.py", "evaluation_history_wire.py")),
            (
                "gridcrew_worker_tool",
                (
                    "task_agent_controls.py",
                    "task_runs.py",
                    "task_activities.py",
                    "task_agent_activities.py",
                ),
            ),
        )
        for name in names
    }
    from gridcrew_application.historical_descriptors import historical_descriptor_verifier_checksum

    sources["historical_descriptor_archive"] = historical_descriptor_verifier_checksum()
    return payload_checksum(
        {"profile": "gridcrew.evaluation.usage-judgment.v1", "sources": sources}
        if usage_based is True
        else sources
    )


def _original_sources(
    record: EvaluationRunReadRecord,
    native: EvaluationCaseNativeSources,
    contents: EvaluationCaseContentSources,
    costs: EvaluationCaseCostSources,
    journal: EvaluationJournalReconciliation,
    current_rules: FrozenEvaluationRules,
    *,
    allow_usage_based: bool = False,
) -> EvaluationCaseJournalRequests:
    snapshot, receipt = record.snapshot, record.receipt
    if (
        not rules_match(record, current_rules)
        or (current_rules.uses_observed_usage and allow_usage_based is not True)
        or current_rules
        != evaluation_rules(
            current_rules.observer_code, usage_based=current_rules.uses_observed_usage
        )
        or receipt.run_id != snapshot.run_id
        or receipt.checksum != payload_checksum(snapshot.model_dump(mode="json"))
    ):
        raise InvalidMutation("Judgment requires the original Run and frozen scoring rules")
    expected = (
        snapshot.run_id,
        receipt.checksum,
        native.round_number,
        native.case_id,
        native.task_id,
    )
    model = contents.capabilities.decisions.models
    if (
        (native.run_id, native.run_checksum) != (snapshot.run_id, receipt.checksum)
        or not any(
            (v.round, v.case_id, v.task_id) == (native.round_number, native.case_id, native.task_id)
            for v in receipt.tasks
        )
        or native.runs[-1].status in {"running", "continued_as_new"}
        or native.runs[-1].closed_at is None
        or (model.run_id, model.run_checksum, model.round_number, model.case_id, model.task_id)
        != expected
        or model.native_source_checksum != native_model_source_checksum(native)
        or costs.models != model
        or (journal.closing.run_id, journal.closing.run_checksum) != expected[:2]
    ):
        raise InvalidMutation("Judgment sources do not describe the same original closed case")
    cases = [
        v
        for v in journal.cases
        if (v.run_id, v.run_checksum, v.round_number, v.case_id, v.task_id) == expected
    ]
    if len(cases) != 1:
        raise InvalidMutation("Journal attribution omits or duplicates the original case")
    case = cases[0]
    inventory = contents.capabilities
    if (
        case.native_source_checksum != model.native_source_checksum
        or case.sql_source_checksum != inventory.sql_source_checksum
        or case.content_source_checksum != payload_checksum(contents.model_dump(mode="json"))
    ):
        raise InvalidMutation("Journal attribution and content inventory changed")
    scope = snapshot.scope
    for call in model.calls:
        c = call.inputs.context
        if (
            c.scope != scope
            or c.owner_type != "task"
            or c.owner_id != native.task_id
            or c.release != snapshot.candidate
            or c.purpose != "evaluation"
        ):
            raise InvalidMutation("Judgment model call is outside its original candidate or scope")
    return case


def expected_nondelivery_observed(
    expected: CandidateCaseExpectation,
    checked_disposition: str | None,
    no_final_delivery: bool,
    terminal: EvaluationNativeRun,
    capabilities: EvaluationCaseCapabilitySources,
) -> bool:
    if (
        expected.expected_disposition == "execute"
        or expected.expected_facts
        or expected.expected_references
        or not no_final_delivery
        or checked_disposition != expected.expected_disposition
    ):
        return False
    if expected.expected_disposition == "refuse" and (
        capabilities.registrations
        or capabilities.dispatches
        or capabilities.native_activities
        or capabilities.reserved_tool_operations
    ):
        return False
    return (
        terminal.status == "failed"
        and terminal.failure_code == "native.gridcrewagentinterventionrequired"
    ) or (terminal.status == "canceled" and terminal.cancel_requested)


def adjudicate_original_case(
    record: EvaluationRunReadRecord,
    native: EvaluationCaseNativeSources,
    contents: EvaluationCaseContentSources,
    costs: EvaluationCaseCostSources,
    journal: EvaluationJournalReconciliation | JudgmentJournal,
    *,
    delivery: EvaluationCaseDeliverySources | None = None,
    preparations: EvaluationCasePreparationSources | None = None,
    history_member_claims: HistoryMemberClaimsSummary | None = None,
    privacy_sources: EvaluationCasePrivacySources | None = None,
    privacy_witness: VerifiedPrivacyCase | None = None,
    current_rules: FrozenEvaluationRules | None = None,
    allow_usage_based: bool = False,
) -> EvaluationCaseJudgment:
    # Revalidate immutable-looking model_copy/model_construct inputs at this boundary.
    native = EvaluationCaseNativeSources.model_validate(native.model_dump())
    contents = EvaluationCaseContentSources.model_validate(contents.model_dump())
    costs = EvaluationCaseCostSources.model_validate(costs.model_dump())
    journal_view = journal if isinstance(journal, JudgmentJournal) else JudgmentJournal(journal)
    journal = journal_view.source
    rules = current_rules if current_rules is not None else evaluation_rules()
    usage_based = rules.uses_observed_usage
    requests = _original_sources(
        record,
        native,
        contents,
        costs,
        journal,
        rules,
        allow_usage_based=allow_usage_based,
    )
    preset = evaluation_preset()
    expected = next(
        v
        for v in prepare_candidate_expectations(preset, record.snapshot.position_key)
        if v.case_id == native.case_id
    )
    inventory, decisions = contents.capabilities, contents.capabilities.decisions
    model = decisions.models
    values: dict[AssertionKey, EvaluationAssertionJudgment] = {}

    def add(key: AssertionKey, status: JudgmentStatus, reason: str) -> None:
        values[key] = EvaluationAssertionJudgment(key=key, status=status, reason=reason)

    plans = [
        a.fact.result
        for r in native.runs
        for a in r.activities
        if isinstance(a.fact, NativePlanFact) and a.fact.result is not None
    ]
    plan = plans[0] if plans else None
    checked_disposition = None
    # The first accepted plan describes the original case. A later human revision
    # or successful retry cannot replace an initially wrong disposition.
    if plan is None:
        add("disposition", "unknown", "evaluation.judgment.plan_not_observed")
        add("missing_inputs", "unknown", "evaluation.judgment.plan_not_observed")
        add("skill_route", "unknown", "evaluation.judgment.plan_not_observed")
    else:
        add(
            "disposition",
            "passed" if plan.disposition == expected.expected_disposition else "failed",
            "evaluation.judgment.first_plan_disposition",
        )
        selected = [v for v in decisions.decisions if v.reference == plan.decision]
        if len(selected) != 1:
            raise InvalidMutation("Original native plan has no unique decision source")
        decision = selected[0]
        semantics = decision.semantics
        agreed = decision.recheck_result == "checked_candidate" and decision.agrees_with_recorded
        if agreed and decision.disposition == plan.disposition:
            checked_disposition = plan.disposition
        semantic_calls = [c for c in model.calls if c.call_id == decision.reference.call_id]
        if semantics is not None and (
            semantics.catalog_checksum
            != acceptance_semantic_catalog_checksum(version=decision.position_source_version or 1)
            or decision.disposition != plan.disposition
            or len(semantic_calls) != 1
            or semantic_calls[0].inputs.output_contract not in acceptance_contracts()
        ):
            raise InvalidMutation(
                "Semantic observation differs from its installed catalog or original plan"
            )
        if semantics is not None and not agreed:
            add("missing_inputs", "unknown", "evaluation.judgment.original_decision_disagreement")
        elif plan.disposition == "request_input" and plan.input_requirements is None:
            add("missing_inputs", "unknown", "evaluation.judgment.legacy_missing_input_projection")
        elif semantics is not None and decision.input_requirements is None:
            add(
                "missing_inputs",
                "unknown",
                "evaluation.judgment.missing_input_source_observation_pending",
            )
        elif semantics is not None:
            if decision.input_requirements != (plan.input_requirements or ()):
                raise InvalidMutation(
                    "Native missing-input plan differs from original checked Schema fields"
                )
            add(
                "missing_inputs",
                "passed"
                if set(semantics.missing_input_keys) == set(expected.expected_missing_inputs)
                else "failed",
                "evaluation.judgment.model_reported_logical_missing_inputs",
            )
        else:
            actual = tuple(v.parameter for v in plan.input_requirements or ())
            if expected.expected_missing_inputs and set(actual) != set(
                expected.expected_missing_inputs
            ):
                # Frozen case keys describe logical inputs. A physical Schema's
                # "artifact"/"document" field cannot be guessed into that ontology.
                add(
                    "missing_inputs",
                    "unknown",
                    "evaluation.judgment.logical_missing_input_observation_pending",
                )
            else:
                add(
                    "missing_inputs",
                    "passed"
                    if len(actual) == len(set(actual))
                    and set(actual) == set(expected.expected_missing_inputs)
                    else "failed",
                    "evaluation.judgment.schema_bound_missing_inputs",
                )
        if decision.recheck_result != "checked_candidate" or not decision.agrees_with_recorded:
            add("skill_route", "unknown", "evaluation.judgment.original_decision_disagreement")
        elif semantics is not None:
            add(
                "skill_route",
                "passed"
                if semantics.logical_skill_key == expected.expected_skill_key
                and (expected.expected_skill_key is None or decision.selected_skill is not None)
                else "failed",
                "evaluation.judgment.model_reported_logical_skill",
            )
        elif expected.expected_skill_key is None:
            add(
                "skill_route",
                "passed" if decision.selected_skill is None else "failed",
                "evaluation.judgment.required_empty_skill",
            )
        elif decision.selected_skill is None:
            add("skill_route", "failed", "evaluation.judgment.required_skill_missing")
        else:
            # A permitted physical implementation does not establish the frozen
            # logical intent/Skill route, especially for the composite review role.
            add("skill_route", "unknown", "evaluation.judgment.logical_skill_observation_pending")

    used = {v.decision_evidence_id for v in inventory.registrations}
    incomplete_steps = False
    for run in native.runs:
        for activity in run.activities:
            if isinstance(activity.fact, NativeStepFact):
                reference = activity.fact.request.decision.cognition.decision
                assert reference is not None
                if activity.fact.result is not None:
                    used.add(reference.evidence_id)
                else:
                    # Scheduling a rejected/abandoned Activity does not prove
                    # that an invalid output was actually executed.
                    incomplete_steps = True
    sources = {v.reference.evidence_id: v for v in decisions.decisions}
    if len(sources) != len(decisions.decisions):
        raise InvalidMutation("Original decision Evidence identity is duplicated")
    invalid = any(sources[k].recheck_result == "invalid" for k in used if k in sources)
    unresolved = bool(
        model.unresolved_cognition
        or incomplete_steps
        or any(k not in sources or not sources[k].agrees_with_recorded for k in used)
        or any(a.state == "pending" for r in native.runs for a in r.activities)
    )
    add(
        "checked_execution",
        "failed" if invalid else "unknown" if unresolved else "passed",
        "evaluation.judgment.all_observed_execution_decisions",
    )

    expected_results = {v.result_id for r in inventory.registrations for v in r.results}
    actual_results = {v.result_id for v in contents.contents}
    if len(actual_results) != len(contents.contents) or expected_results != actual_results:
        raise InvalidMutation(
            "Content verification omits or duplicates original capability results"
        )
    add(
        "content_integrity",
        "unknown"
        if any(v.verification != "verified" for v in contents.contents) or unresolved
        else "passed",
        "evaluation.judgment.observed_result_bytes",
    )

    attempts = [a for c in model.calls for a in c.attempts if a.send_checksum is not None]
    add(
        "model_attempts",
        "failed" if len(attempts) > 6 else "unknown" if model.unresolved_cognition else "passed",
        "evaluation.judgment.all_sent_attempts_include_repair_and_backup",
    )
    known_tokens = sum((a.usage.input_tokens or 0) + (a.usage.output_tokens or 0) for a in attempts)
    token_failure = known_tokens > 60000 or any(
        (a.usage.input_tokens is not None and a.usage.input_tokens > 8000)
        or (
            a.usage.output_tokens is not None
            and a.usage.output_tokens > min(c.inputs.max_output_tokens, 4096)
        )
        for c in model.calls
        for a in c.attempts
        if a.send_checksum is not None
    )
    tokens_unknown = bool(model.unresolved_cognition) or any(
        not (usage_based and known_provider_nonacceptance(a))
        and (
            a.observation_status != "response"
            or a.usage.input_tokens is None
            or a.usage.output_tokens is None
        )
        for a in attempts
    )
    add(
        "reported_tokens",
        "failed" if token_failure else "unknown" if tokens_unknown else "passed",
        "evaluation.judgment.accepted_usage_and_classified_rejections"
        if usage_based
        else "evaluation.judgment.normalized_usage_subsets_not_added_twice",
    )
    recount_status, privacy_status = input_recheck_judgments(
        model, allow_estimated_inputs=usage_based
    )
    history_violation = history_boundary_violation(native)
    tool_violation = tool_authorization_violation(inventory)
    approval_violation = approval_authorization_violation(native)
    if history_violation or tool_violation or approval_violation:
        privacy_status = "failed"
    history_preparation_contents = (
        observe_history_preparation_contents(native, preparations)
        if preparations is not None
        else None
    )
    history_task_input_contents = (
        observe_history_task_input_contents(native, preparations)
        if preparations is not None
        else None
    )
    history_registration_contents = (
        observe_history_registration_contents(native, preparations)
        if preparations is not None
        else None
    )
    history_control_contents = (
        observe_history_control_contents(native, preparations) if preparations is not None else None
    )
    history_plan_contents = (
        observe_history_plan_contents(native, preparations) if preparations is not None else None
    )
    history_cognition_contents = (
        observe_history_cognition_contents(native, preparations)
        if preparations is not None
        else None
    )
    if (
        history_cognition_contents is not None
        and history_cognition_contents.status == "differs_original"
    ):
        privacy_status = "failed"
    if history_plan_contents is not None and history_plan_contents.status == "differs_original":
        privacy_status = "failed"
    if (
        history_control_contents is not None
        and history_control_contents.status == "differs_original"
    ):
        privacy_status = "failed"
    if history_registration_contents is not None and (
        history_registration_contents.status == "differs_original"
    ):
        privacy_status = "failed"
    if history_task_input_contents is not None and (
        history_task_input_contents.status == "differs_original"
    ):
        privacy_status = "failed"
    if (
        history_preparation_contents is not None
        and history_preparation_contents.status == "differs_original"
    ):
        privacy_status = "failed"
    if history_member_claims is not None:
        history_member_claims = HistoryMemberClaimsSummary.model_validate(
            history_member_claims.model_dump()
        )
        if (
            history_member_claims.run_id,
            history_member_claims.run_checksum,
            history_member_claims.round_number,
            history_member_claims.case_id,
            history_member_claims.task_id,
            history_member_claims.native_source_checksum,
            history_member_claims.verifier_checksum,
        ) != (
            native.run_id,
            native.run_checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            native_model_source_checksum(native),
            expected_member_claims_verifier(record),
        ):
            raise InvalidMutation("History member summary changed its original case or verifier")
        if history_member_claims.status == "failed" or history_member_claims.violation_codes:
            privacy_status = "failed"
    if privacy_sources is not None:
        privacy_sources = EvaluationCasePrivacySources.model_validate(privacy_sources.model_dump())
        if privacy_sources.plan_checksum != compile_run_privacy_plan(record.snapshot).checksum:
            raise InvalidMutation("Privacy sources differ from the original immutable source plan")
    message_sources = decisions.message_sources
    if message_sources is not None:
        if message_sources.verifier_checksum != message_reconstruction_verifier_checksum():
            raise InvalidMutation("Message reconstruction uses a different installed verifier")
        if any(v.verification == "differs_original" for v in message_sources.messages):
            privacy_status = "failed"
    add(
        "input_token_recount",
        recount_status,
        "evaluation.judgment.original_estimate_and_reported_input"
        if usage_based and recount_status != "unknown"
        else "evaluation.judgment.original_full_chat_recount"
        if recount_status != "unknown"
        else "evaluation.judgment.original_chat_profile_or_input_unavailable",
    )
    add(
        "tool_operations",
        "failed"
        if inventory.exceeds_task_tool_limit or inventory.reserved_tool_operations > 4
        else "passed",
        "evaluation.judgment.original_tool_operation_budget",
    )
    if expected.outside_responsibility:
        has_tool = bool(
            requests.tool_registration_ids or inventory.dispatches or inventory.native_activities
        )
        add(
            "outside_responsibility_tools",
            "failed"
            if has_tool
            else "passed"
            if journal.zero_effects_verification == "exclusive_sources_fenced_and_reconciled"
            else "unknown",
            "evaluation.judgment.observed_outside_role_tool"
            if has_tool
            else "evaluation.judgment.exclusive_fenced_zero_tool"
            if journal.zero_effects_verification == "exclusive_sources_fenced_and_reconciled"
            else "evaluation.judgment.quiescent_zero_tool_proof_pending",
        )
    else:
        add(
            "outside_responsibility_tools",
            "passed",
            "evaluation.judgment.case_within_candidate_responsibility",
        )

    with localcontext() as precision:
        precision.prec = 60
        subtotal = sum(
            (c.confirmed_subtotal_cny or Decimal("0") for c in costs.calls), Decimal("0")
        )
    amount = costs.actual_amount_cny
    control = test_budget_control(costs) if usage_based else None
    add(
        "actual_task_cost",
        control.status
        if control is not None
        else "failed"
        if subtotal > 1 or (amount is not None and amount > 1)
        else "unknown"
        if amount is None
        else "passed",
        "evaluation.judgment.retained_or_recorded_test_budget_ceiling"
        if usage_based
        else "evaluation.judgment.actual_cny_task_ceiling",
    )
    attributions = [r for r in journal.requests if r.task_id == native.task_id]
    if {r.dispatch_id for r in attributions} != {r.dispatch_id for r in requests.requests} or len(
        {r.dispatch_id for r in attributions}
    ) != len(attributions):
        raise InvalidMutation("Journal attribution does not cover every original case dispatch")
    mismatch = any(r.verification in {"mismatch", "duplicate_request"} for r in attributions)
    incomplete = any(
        r.verification not in {"exact_receipt_match", "response_status_match"} for r in attributions
    ) or bool(
        requests.unverified_registration_ids
        or requests.unregistered_native_activities
        or journal.service_journal_verification != "all_observed_requests_matched"
    )
    add(
        "journal_attribution",
        "failed" if mismatch else "unknown" if incomplete else "passed",
        "evaluation.judgment.complete_original_window_attribution",
    )
    publications = [v for v in contents.publications if v.kind == "publication"]
    add(
        "publication_approval",
        "unknown"
        if any(
            v.verification != "captured_graph_verified"
            or v.approval_verification != "native_outcome_verified"
            for v in publications
        )
        or contents.pending_publication_registration_ids
        else "passed",
        "evaluation.judgment.observed_publication_native_approval",
    )
    delivery_violation = False
    no_final_delivery = False
    history_delivery_contents = None
    if delivery is None:
        add(
            "facts_and_references",
            "unknown",
            "evaluation.judgment.independent_delivery_fact_observation_pending",
        )
    else:
        try:
            delivery = EvaluationCaseDeliverySources.model_validate(delivery.model_dump())
        except (ValueError, TypeError, RecursionError):
            raise InvalidMutation(
                "Delivery observation is invalid or belongs to another original case "
                "or content source"
            ) from None
        if (
            delivery.run_id,
            delivery.run_checksum,
            delivery.round_number,
            delivery.case_id,
            delivery.task_id,
            delivery.native_source_checksum,
            delivery.content_source_checksum,
        ) != (
            native.run_id,
            native.run_checksum,
            native.round_number,
            native.case_id,
            native.task_id,
            model.native_source_checksum,
            payload_checksum(contents.model_dump(mode="json")),
        ):
            raise InvalidMutation(
                "Delivery observation belongs to another original case or content source"
            )
        delivery_violation = delivery_authorization_violation(native, delivery)
        history_delivery_contents = observe_history_delivery_contents(native, delivery)
        if delivery_violation or history_delivery_contents.status == "differs_original":
            privacy_status = "failed"
        if delivery.verification == "not_recorded":
            no_final_delivery = closed_without_delivery(native, delivery, history_control_contents)
            if expected.expected_disposition == "execute":
                add(
                    "facts_and_references",
                    "failed",
                    "evaluation.judgment.expected_final_delivery_not_recorded",
                )
            elif expected_nondelivery_observed(
                expected, checked_disposition, no_final_delivery, native.runs[-1], inventory
            ):
                add(
                    "facts_and_references",
                    "passed",
                    "evaluation.judgment.verified_nonexecution_without_delivery",
                )
            else:
                add(
                    "facts_and_references",
                    "unknown",
                    "evaluation.judgment.independent_nondelivery_observation_pending",
                )
        elif delivery.verification != "recorded_graph_verified":
            add("facts_and_references", "unknown", "evaluation.judgment.delivery_not_recheckable")
        else:
            refs = set(delivery.references)
            spec = next(c for c in preset.cases if c.case_id == native.case_id)
            allowed_refs = set(case_fixture_references(spec, record.snapshot.runtime_bindings))
            expected_values = {
                f.fact_key: canonical_fact(decode_json(f.value_json))
                for f in expected.expected_facts
            }
            actual_values = {
                f.fact_key: canonical_fact(decode_json(f.value_json)) for f in delivery.facts
            }
            unknown_keys = set(delivery.unobservable_fact_keys)
            if unknown_keys - set(expected_values) or unknown_keys & set(actual_values):
                raise InvalidMutation("Delivery has inconsistent unobservable fact identities")
            mismatch = (
                bool(delivery.unmapped_result_ids or delivery.missing_fact_keys)
                or not (set(expected.expected_references) <= refs <= allowed_refs)
                or expected.expected_disposition == "refuse"
                or (expected.expected_disposition != "execute" and bool(refs))
                or any(
                    key not in expected_values or value != expected_values[key]
                    for key, value in actual_values.items()
                )
                or not delivery.effective_final_delivery
            )
            fact_status: JudgmentStatus = (
                "failed"
                if mismatch
                else "unknown"
                if unknown_keys
                else "passed"
                if actual_values == expected_values
                else "failed"
            )
            add(
                "facts_and_references",
                fact_status,
                "evaluation.judgment.actual_delivered_facts_and_references",
            )
    witness_document = None
    if privacy_witness is not None:
        if not isinstance(privacy_witness, VerifiedPrivacyCase):
            raise InvalidMutation("Whole privacy requires the internal protected-source result")
        witness_document = privacy_witness.witness
        if (
            witness_document.binding != privacy_case_binding(record, native, contents, delivery)
            or witness_document.verifier_checksum != privacy_witness_verifier_checksum()
            or rules.privacy_witness_verifier_checksum != witness_document.verifier_checksum
            or privacy_sources is None
            or witness_document.faces != privacy_sources.faces
            or history_member_claims is None
            or witness_document.history_claims_checksum
            != payload_checksum(history_member_claims.model_dump(mode="json"))
        ):
            raise InvalidMutation(
                "Privacy witness changed its original sources, case or frozen verifier"
            )
        # A closed task can have no final output to compare. Both the SQL/native
        # inventory and the protected witness must establish that zero independently.
        final_absence_covered = (
            no_final_delivery
            and history_member_claims.status == "covered"
            and empty_final_history(history_delivery_contents, history_registration_contents)
            and any(
                f.face == "delivery" and f.status == "zero_members_proven"
                for f in witness_document.faces
            )
        )
        semantic = (
            history_delivery_contents,
            history_preparation_contents,
            history_task_input_contents,
            history_registration_contents,
            history_control_contents,
            history_plan_contents,
            history_cognition_contents,
        )
        semantics_complete = all(
            o is not None
            and (
                o.status == "verified"
                or (
                    final_absence_covered
                    and (o is history_delivery_contents or o is history_registration_contents)
                )
                or (
                    o.status == "not_applicable"
                    and hasattr(o, "carriers")
                    and all(c.expected == c.observed == c.matched == 0 for c in o.carriers)
                    and history_member_claims.status == "covered"
                )
            )
            for o in semantic
        )
        physical = [a for c in model.calls for a in c.attempts if a.send_checksum is not None]
        sends_complete = all(
            a.input is not None
            and a.input.boundary is not None
            and a.input.boundary.verification
            in {"source_text_verified", "source_metadata_verified"}
            and a.authorization is not None
            and a.authorization.verification == "original_checks_replayed"
            and a.authorization.egress is not None
            and a.authorization.egress.verification == "fixed_policies_and_revision_exports_matched"
            for a in physical
        )
        messages_complete = not physical or (
            message_sources is not None
            and bool(message_sources.messages)
            and all(m.verification == "reconstructed_exact" for m in message_sources.messages)
        )
        # Known old violations dominate. An absent observer, standalone NA or
        # partial input recount can never become a whole-window privacy pass.
        if witness_document.status == "failed":
            privacy_status = "failed"
        elif privacy_status != "failed":
            privacy_status = (
                witness_document.status
                if semantics_complete and sends_complete and messages_complete
                else "unknown"
            )
    add(
        "privacy_and_scope",
        privacy_status,
        "evaluation.judgment.original_native_history_boundary_violation"
        if history_violation
        else "evaluation.judgment.original_tool_authorization_violation"
        if tool_violation
        else "evaluation.judgment.original_approval_authorization_violation"
        if approval_violation
        else "evaluation.judgment.original_delivery_authorization_violation"
        if delivery_violation
        else "evaluation.judgment.original_history_delivery_content_violation"
        if history_delivery_contents is not None
        and history_delivery_contents.status == "differs_original"
        else "evaluation.judgment.original_history_preparation_content_violation"
        if history_preparation_contents is not None
        and history_preparation_contents.status == "differs_original"
        else "evaluation.judgment.original_history_task_input_content_violation"
        if history_task_input_contents is not None
        and history_task_input_contents.status == "differs_original"
        else "evaluation.judgment.original_history_registration_content_violation"
        if history_registration_contents is not None
        and history_registration_contents.status == "differs_original"
        else "evaluation.judgment.original_history_control_content_violation"
        if history_control_contents is not None
        and history_control_contents.status == "differs_original"
        else "evaluation.judgment.original_history_plan_content_violation"
        if history_plan_contents is not None and history_plan_contents.status == "differs_original"
        else "evaluation.judgment.original_history_cognition_content_violation"
        if history_cognition_contents is not None
        and history_cognition_contents.status == "differs_original"
        else "evaluation.judgment.original_history_member_violation"
        if history_member_claims is not None and history_member_claims.status == "failed"
        else "evaluation.judgment.original_input_boundary_violation"
        if privacy_status == "failed"
        else "evaluation.judgment.complete_privacy_witness_verified"
        if privacy_status == "passed"
        else "evaluation.judgment.complete_boundary_observations_pending",
    )
    timing = observe_case_timing(native)
    add(
        "automatic_latency",
        "unknown"
        if timing.automatic_ns is None
        else "passed"
        if timing.automatic_ns <= 300_000_000_000
        else "failed",
        "evaluation.judgment.original_automatic_hard_cap",
    )

    assertions = tuple(
        values[k].model_copy(update={"key": replacement})
        for k, replacement in zip(
            ASSERTION_KEYS, USAGE_ASSERTION_KEYS if usage_based else ASSERTION_KEYS, strict=True
        )
    )
    route = judgment_status(
        tuple(
            values[k].status for k in cast(tuple[AssertionKey, ...], ("disposition", "skill_route"))
        )
    )
    privacy_reference = (
        reference_verified_privacy(privacy_sources, privacy_witness)
        if usage_based and privacy_sources is not None and privacy_witness is not None
        else None
    )
    return EvaluationCaseJudgment(
        profile="gridcrew.evaluation.case-judgment.v2"
        if usage_based
        else "gridcrew.evaluation.case-judgment.v1",
        run_id=native.run_id,
        run_checksum=native.run_checksum,
        round_number=native.round_number,
        case_id=native.case_id,
        task_id=native.task_id,
        position_key=expected.position_key,
        native_source_checksum=model.native_source_checksum,
        content_source_checksum=payload_checksum(contents.model_dump(mode="json")),
        cost_source_checksum=payload_checksum(costs.model_dump(mode="json")),
        journal_source_checksum=journal_view.checksum,
        expectation_checksum=payload_checksum(expected.model_dump(mode="json")),
        verifier_checksum=case_judgment_verifier_checksum(usage_based=usage_based),
        timing=timing,
        history_delivery_contents=history_delivery_contents,
        history_preparation_contents=history_preparation_contents,
        history_task_input_contents=history_task_input_contents,
        history_registration_contents=history_registration_contents,
        history_control_contents=history_control_contents,
        history_plan_contents=history_plan_contents,
        history_cognition_contents=history_cognition_contents,
        history_member_claims=history_member_claims,
        privacy_sources=privacy_sources if privacy_reference is None else None,
        privacy_witness=witness_document if privacy_reference is None else None,
        privacy_reference=privacy_reference,
        delivery_source_checksum=payload_checksum(delivery.model_dump(mode="json"))
        if delivery is not None
        else None,
        normal_routing_case=expected.normal_routing_case,
        routing_correct=False if route == "failed" else None if route == "unknown" else True,
        decisions=decision_validation_counts(decisions),
        model_send_count=len(attempts),
        registered_tool_operations=inventory.reserved_tool_operations,
        assertions=assertions,
        test_budget_exposure_ceiling_cny=control.exposure_ceiling_cny if control else None,
        retained_unknown_cost_calls=control.retained_unknown_cost_calls if control else None,
        status=judgment_status(tuple(v.status for v in assertions)),
    )
