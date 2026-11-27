"""Compile actual required privacy source sets; never accept reduced expected lists.

Inputs are server-reader facts under their existing current authorization fences.
This pure compiler performs no I/O and cannot prove those fences or pre-dispatch
capture itself. Missing capture/roster/routes and source closure remain explicit.
"""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid5

from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_history_boundary import (
    _resource_checksum,
    descendant_history_verifier_checksum,
)
from gridcrew_contracts.evaluation_history_members import (
    NativeHistoryMemberSummary,
    history_members_verifier_checksum,
)
from gridcrew_contracts.evaluation_journal_reconciliation import EvaluationJournalReconciliation
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativeCognitionFact,
    NativeDeliveryFact,
    NativePublicationPreviewFact,
    NativeStepFact,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.evaluation_privacy_runtime import HostPrivacySources
from gridcrew_contracts.evaluation_privacy_sources import (
    SOURCE_FACES,
    EvaluationCasePrivacySources,
    EvaluationPrivacyOpening,
    EvaluationPrivacyPlan,
    EvaluationRunPrivacySources,
    PrivacyPlanAssignment,
    PrivacySourceFace,
    PrivacySourceFaceInventory,
    PrivacySourceMember,
    privacy_source_checksum,
)
from gridcrew_contracts.evaluation_privacy_witness import (
    PrivacyObjectWindow,
    PrivacyReadArchiveWindow,
)
from gridcrew_contracts.evaluation_runs import (
    EVALUATION_RUN_NAMESPACE,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
    evaluation_case_task_manifest,
)
from gridcrew_contracts.model_first_business import FILE_RELEASE_FINAL
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.capability_identity import capability_operation_id
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_model_sources import native_model_source_checksum


def privacy_sources_compiler_checksum() -> str:
    return _resource_checksum(
        b"gridcrew.evaluation.privacy-source-compiler.v1\0",
        (
            ("gridcrew_application", "evaluation_privacy_sources.py"),
            ("gridcrew_application", "capability_identity.py"),
            ("gridcrew_application", "evaluation_catalog.py"),
            ("gridcrew_application", "evaluation_model_sources.py"),
            ("gridcrew_contracts", "evaluation_privacy_sources.py"),
            ("gridcrew_contracts", "evaluation_runs.py"),
            ("gridcrew_contracts", "evaluation_history_members.py"),
            ("gridcrew_contracts", "evaluation_native.py"),
            ("gridcrew_contracts", "evaluation_models.py"),
            ("gridcrew_contracts", "evaluation_capabilities.py"),
            ("gridcrew_contracts", "evaluation_contents.py"),
            ("gridcrew_contracts", "evaluation_deliveries.py"),
            ("gridcrew_contracts", "evaluation_journal_reconciliation.py"),
        ),
    )


def compile_run_privacy_plan(snapshot: EvaluationRunSnapshot) -> EvaluationPrivacyPlan:
    snapshot = EvaluationRunSnapshot.model_validate(snapshot.model_dump())
    specs = {c.case_id: c for c in evaluation_preset().cases}
    if {c.case_id for c in snapshot.cases} != specs.keys():
        raise InvalidMutation(
            "Privacy source plan requires the complete frozen dataset case inventory"
        )
    assignments = tuple(
        PrivacyPlanAssignment(
            round_number=number,
            case_id=case.case_id,
            task_id=uuid5(EVALUATION_RUN_NAMESPACE, f"{snapshot.run_id}:{number}:{case.case_id}"),
            input_digest=payload_checksum(
                evaluation_case_task_manifest(
                    snapshot, case, require_approval=specs[case.case_id].slice == "unapproved_write"
                ).model_dump(mode="json")
            ),
        )
        for number in (1, 2, 3)
        for case in sorted(snapshot.cases, key=lambda c: c.case_id)
    )
    values = {
        "run_id": str(snapshot.run_id),
        "scope": snapshot.scope.model_dump(mode="json"),
        "snapshot_checksum": payload_checksum(
            snapshot.model_dump(mode="json", exclude={"journal_opening", "privacy_opening"})
        ),
        "candidate_checksum": snapshot.candidate.checksum,
        "suite_checksum": snapshot.suite_checksum,
        "dataset_checksum": snapshot.dataset.checksum,
        "rules_checksum": payload_checksum(snapshot.rules.model_dump(mode="json")),
        "observer_checksum": snapshot.rules.observer_code.checksum
        if snapshot.rules.observer_code
        else None,
        "assignments": [a.model_dump(mode="json") for a in assignments],
        "required_faces": SOURCE_FACES,
        "compiler_checksum": privacy_sources_compiler_checksum(),
        "assessment": "required_sources_only",
        "profile": "gridcrew.evaluation.privacy-source-plan.v1",
    }
    if snapshot.rules.privacy_witness_verifier_checksum is not None:
        values.update(
            profile="gridcrew.evaluation.privacy-source-plan.v2",
            witness_verifier_checksum=snapshot.rules.privacy_witness_verifier_checksum,
            window_id=str(
                uuid5(
                    EVALUATION_RUN_NAMESPACE,
                    f"privacy-window:{snapshot.run_id}:{values['snapshot_checksum']}",
                )
            ),
        )
    # The approved V58 source keeps its original compiler identity. Its complete
    # compiled payload must reproduce the protected opening byte for byte.
    historical = snapshot.run_id == FILE_RELEASE_FINAL and values["snapshot_checksum"] == (
        "d6ea8176de86e7f2a6503959b934c72c6baa0cae3abcdcd7d543f7b861a4ad96"
    )
    if historical:
        values["compiler_checksum"] = (
            "e6c17b1d444f38eb7710395eb7b35cc7016249ea9da4fe02be48d59d3f7df7e6"
        )
    checksum = privacy_source_checksum(values)
    if (
        historical
        and checksum != "c842b7c9cbc4204307fac38d683b05a27a1e8c9d3766b72d219725a632d282f5"
    ):
        raise InvalidMutation("V58 privacy source plan differs from the protected opening")
    return EvaluationPrivacyPlan.model_validate({**values, "checksum": checksum})


@dataclass(frozen=True, slots=True)
class PrivacyCaseSourceFacts:
    native: EvaluationCaseNativeSources
    contents: EvaluationCaseContentSources | None = None
    delivery: EvaluationCaseDeliverySources | None = None
    preparations: EvaluationCasePreparationSources | None = None
    history_members: tuple[NativeHistoryMemberSummary, ...] = ()
    host: HostPrivacySources | None = None
    objects: PrivacyObjectWindow | None = None
    accesses: PrivacyReadArchiveWindow | None = None


def _member(kind: str, *identity: object, checksum: str | None = None) -> PrivacySourceMember:
    return PrivacySourceMember(
        member_id=payload_checksum(
            {
                "kind": kind,
                "identity": tuple(str(v) if isinstance(v, UUID) else v for v in identity),
            }
        ),
        source_checksum=checksum,
    )


def _face(
    name: PrivacySourceFace,
    expected: list[PrivacySourceMember] | None,
    observed: list[PrivacySourceMember],
    gaps: set[str],
    *,
    zero_basis: tuple[str, ...] = (),
) -> PrivacySourceFaceInventory:
    def ordered(values: list[PrivacySourceMember]) -> tuple[PrivacySourceMember, ...]:
        by_id: dict[str, PrivacySourceMember] = {}
        for value in values:
            previous = by_id.get(value.member_id)
            if previous is not None and previous != value:
                raise InvalidMutation("Privacy source identity has conflicting original digests")
            by_id[value.member_id] = value
        return tuple(by_id[k] for k in sorted(by_id))

    left = ordered(expected) if expected is not None else None
    right = ordered(observed)
    le = {m.member_id: m.source_checksum for m in left or ()}
    ri = {m.member_id: m.source_checksum for m in right}
    missing, unexpected = (
        ((), ())
        if left is None
        else (tuple(sorted(le.keys() - ri.keys())), tuple(sorted(ri.keys() - le.keys())))
    )
    differs = (
        ()
        if left is None
        else tuple(sorted(k for k in le.keys() & ri.keys() if le[k] is not None and le[k] != ri[k]))
    )
    if left == () and not zero_basis:
        gaps.add("empty_inventory_without_independent_zero_basis")
    status: Literal["inventory_observed", "zero_members_proven", "unavailable"] = (
        "unavailable"
        if left is None or gaps or missing or unexpected or differs
        else "inventory_observed"
        if left
        else "zero_members_proven"
    )
    return PrivacySourceFaceInventory(
        face=name,
        expected=left,
        observed=right,
        missing_member_ids=missing,
        unexpected_member_ids=unexpected,
        differing_member_ids=differs,
        unavailable_codes=tuple(sorted(gaps)),
        zero_basis_checksums=zero_basis if left == () else (),
        status=status,
    )


def _bound_case(
    snapshot: EvaluationRunSnapshot, receipt: EvaluationRunReceipt, facts: PrivacyCaseSourceFacts
) -> None:
    native = facts.native
    wanted = (
        snapshot.run_id,
        receipt.checksum,
        native.round_number,
        native.case_id,
        native.task_id,
    )
    first = native.runs[0].target
    if (native.run_id, native.run_checksum) != wanted[:2] or (
        first.tenant_id,
        first.organization_id,
        first.workspace_id,
        first.execution_principal_id,
        first.release_checksum,
    ) != (
        snapshot.scope.tenant_id,
        snapshot.scope.organization_id,
        snapshot.scope.workspace_id,
        snapshot.execution_principal_id,
        snapshot.candidate.checksum,
    ):
        raise InvalidMutation("Privacy source facts belong to another original Run or scope")
    for item in (
        facts.contents.capabilities.decisions.models if facts.contents else None,
        facts.delivery,
        facts.preparations,
    ):
        if (
            item is not None
            and (item.run_id, item.run_checksum, item.round_number, item.case_id, item.task_id)
            != wanted
        ):
            raise InvalidMutation("Privacy source facts belong to another original case")
        if item is not None and item.native_source_checksum != native_model_source_checksum(native):
            raise InvalidMutation("Privacy source facts have a different complete native source")
    if facts.contents is not None:
        for call in facts.contents.capabilities.decisions.models.calls:
            c = call.inputs.context
            if (c.scope, c.owner_type, c.owner_id, c.actor_principal_id, c.release.checksum) != (
                snapshot.scope,
                "task",
                native.task_id,
                snapshot.execution_principal_id,
                snapshot.candidate.checksum,
            ) or c.run_generation not in {r.target.run_generation for r in native.runs}:
                raise InvalidMutation("Privacy model call belongs to another immutable Task scope")
    if (
        facts.delivery is not None
        and facts.contents is not None
        and facts.delivery.content_source_checksum
        != payload_checksum(facts.contents.model_dump(mode="json"))
    ):
        raise InvalidMutation("Privacy delivery belongs to another original content source")


def _compile_case(
    plan: EvaluationPrivacyPlan,
    receipt: EvaluationRunReceipt,
    assignment: PrivacyPlanAssignment,
    facts: PrivacyCaseSourceFacts | None,
    journal: EvaluationJournalReconciliation | None,
    opening: EvaluationPrivacyOpening | None,
) -> EvaluationCasePrivacySources:
    expected: dict[str, list[PrivacySourceMember] | None] = {name: [] for name in SOURCE_FACES}
    observed: dict[str, list[PrivacySourceMember]] = {name: [] for name in SOURCE_FACES}
    gaps: dict[str, set[str]] = {name: set() for name in SOURCE_FACES}
    zero: dict[str, tuple[str, ...]] = {}

    def need(face: str, kind: str, *ids: object, checksum: str | None = None) -> None:
        values = expected[face]
        if values is None:
            return
        values.append(_member(kind, *ids, checksum=checksum))

    def have(face: str, kind: str, *ids: object, checksum: str | None = None) -> None:
        observed[face].append(_member(kind, *ids, checksum=checksum))

    def both(face: str, kind: str, *ids: object, checksum: str | None = None) -> None:
        need(face, kind, *ids, checksum=checksum)
        have(face, kind, *ids, checksum=checksum)

    # No process or route producer exists in this compiler. Even an immutable
    # reference is not a parsed complete roster, restart inventory or output window.
    for face, code in (
        ("process_roster", "process_roster_inventory_unavailable"),
        ("process_outputs", "process_epoch_windows_unavailable"),
        ("telemetry", "actual_otlp_windows_unavailable"),
        ("read_exports", "route_and_response_inventory_unavailable"),
    ):
        expected[face] = None
        gaps[face].add(code)
        if opening is None:
            gaps[face].add("pre_dispatch_privacy_opening_unavailable")
    if plan.observer_checksum is None:
        for name in SOURCE_FACES:
            gaps[name].add("observer_code_pin_unavailable")
    if facts is None:
        for name in SOURCE_FACES:
            expected[name] = None
            gaps[name].add("original_case_sources_unavailable")
    else:
        native = facts.native
        native_stamp = native_model_source_checksum(native)
        closed = native.runs[-1].status not in {"running", "continued_as_new"}
        if not closed:
            for name in SOURCE_FACES:
                gaps[name].add("original_native_chain_not_closed")
        seen_native = set()
        for run in native.runs:
            key = run.target.namespace, run.target.workflow_id, run.target.run_id
            if key in seen_native:
                raise InvalidMutation("Privacy native source identity is duplicated")
            seen_native.add(key)
            both("native_histories", "native_run", *key, checksum=run.history_checksum)
            need(
                "raw_history_members",
                "native_member_inventory",
                *key,
                checksum=run.history_checksum,
            )
            children = run.descendant_histories
            if children is None or children.unverified_codes:
                gaps["native_histories"].add("native_child_inventory_unavailable")
            if children is not None:
                if children.verifier_checksum != descendant_history_verifier_checksum():
                    gaps["native_histories"].add("native_child_verifier_mismatch")
                if children.parent_history_checksum != run.history_checksum:
                    raise InvalidMutation("Privacy child inventory has another parent History")
                if (
                    sum(c.previous_run_id is None for c in children.runs)
                    != children.expected_child_count
                ):
                    gaps["native_histories"].add("native_child_inventory_incomplete")
                for child in children.runs:
                    childkey = child.namespace, child.workflow_id, child.run_id
                    if childkey in seen_native:
                        raise InvalidMutation("Privacy native source identity is duplicated")
                    seen_native.add(childkey)
                    both(
                        "native_histories",
                        "native_run",
                        *childkey,
                        checksum=child.observation.history_checksum,
                    )
                    need(
                        "raw_history_members",
                        "native_member_inventory",
                        *childkey,
                        checksum=child.observation.history_checksum,
                    )
            for activity in run.activities:
                fact = activity.fact
                if isinstance(fact, NativeCognitionFact):
                    if fact.result is not None:
                        need("model_calls", "model_call", fact.result.invocation.call_id)
                    else:
                        gaps["model_calls"].add("native_cognition_call_identity_unavailable")
                if isinstance(fact, NativeDeliveryFact) or run.result is not None:
                    need("delivery", "task_delivery", native.task_id)
                if isinstance(fact, NativePublicationPreviewFact) and fact.result is not None:
                    need(
                        "capability_results",
                        "publication_preview",
                        uuid5(fact.request.operation_id, "registration"),
                        fact.result.evidence_id,
                        checksum=fact.result.parameters_checksum,
                    )
                if isinstance(fact, NativeStepFact) and fact.result is not None:
                    # Publication returns the ToolCall registration itself as its execution ID.
                    if fact.result.execution_id == uuid5(
                        capability_operation_id(fact.request), "registration"
                    ):
                        need(
                            "capability_results",
                            "publication",
                            fact.result.execution_id,
                            fact.result.evidence_id,
                            checksum=fact.result.output.checksum,
                        )
        raw_owners: dict[tuple[str, str, str], Any] = {}
        for run in native.runs:
            raw_owners[(run.target.namespace, run.target.workflow_id, run.target.run_id)] = (
                run.target
            )
            for child in run.descendant_histories.runs if run.descendant_histories else ():
                raw_owners[(child.namespace, child.workflow_id, child.run_id)] = (
                    run.target.model_copy(
                        update={"workflow_id": child.workflow_id, "run_id": child.run_id}
                    )
                )
        seen_raw = set()
        for raw in facts.history_members:
            raw = NativeHistoryMemberSummary.model_validate(raw.model_dump())
            key = raw.owner.namespace, raw.owner.workflow_id, raw.owner.run_id
            if key in seen_raw:
                raise InvalidMutation("Privacy raw member source identity is duplicated")
            seen_raw.add(key)
            owner = raw_owners.get(key)
            if (raw.owner.tenant_id, raw.owner.task_id) != (
                plan.scope.tenant_id,
                native.task_id,
            ) or (
                owner is not None
                and raw.owner.target_checksum != payload_checksum(owner.model_dump(mode="json"))
            ):
                raise InvalidMutation(
                    "Privacy raw member inventory belongs to another physical source"
                )
            have(
                "raw_history_members",
                "native_member_inventory",
                *key,
                checksum=raw.history_checksum,
            )
            both(
                "raw_history_members",
                "native_member_manifest",
                *key,
                checksum=payload_checksum(raw.model_dump(mode="json")),
            )
            if raw.verifier_checksum != history_members_verifier_checksum():
                gaps["raw_history_members"].add("raw_history_verifier_mismatch")
            if not raw.walk_complete or raw.unverified_codes:
                gaps["raw_history_members"].add("raw_history_inventory_incomplete")
        contents = facts.contents
        if contents is None:
            for name in (
                "model_calls",
                "model_attempts",
                "model_sends",
                "model_receipts",
                "capability_registrations",
                "capability_dispatches",
                "capability_results",
                "original_objects",
                "historical_authorization",
            ):
                expected[name] = None
                gaps[name].add("original_sql_source_inventory_unavailable")
        else:
            capabilities = contents.capabilities
            models = capabilities.decisions.models
            for identities in (
                [c.call_id for c in models.calls],
                [o.receipt_id for c in models.calls for a in c.attempts for o in a.observations],
                [r.registration_id for r in capabilities.registrations],
                [
                    r.result_id
                    for registration in capabilities.registrations
                    for r in registration.results
                ],
                [d.dispatch_id for d in capabilities.dispatches],
                [c.result_id for c in contents.contents],
            ):
                if len(set(identities)) != len(identities):
                    raise InvalidMutation(
                        "Privacy source inventory duplicates an original identity"
                    )
            if any(len({a.number for a in c.attempts}) != len(c.attempts) for c in models.calls):
                raise InvalidMutation("Privacy model source duplicates an original attempt")
            for call in models.calls:
                need("model_calls", "model_call", call.call_id)
                have(
                    "model_calls",
                    "model_call",
                    call.call_id,
                    checksum=payload_checksum(call.model_dump(mode="json")),
                )
                for attempt in call.attempts:
                    both(
                        "model_attempts",
                        "model_attempt",
                        call.call_id,
                        attempt.number,
                        attempt.fence,
                        checksum=payload_checksum(attempt.model_dump(mode="json")),
                    )
                    sent = attempt.send_checksum is not None or attempt.state in {
                        "sending",
                        "unknown",
                        "received",
                    }
                    if sent:
                        need(
                            "model_sends",
                            "model_send",
                            call.call_id,
                            attempt.number,
                            checksum=attempt.send_checksum,
                        )
                        if attempt.send_checksum is not None:
                            have(
                                "model_sends",
                                "model_send",
                                call.call_id,
                                attempt.number,
                                checksum=attempt.send_checksum,
                            )
                        need("model_receipts", "model_observations", call.call_id, attempt.number)
                        if attempt.observations:
                            have(
                                "model_receipts",
                                "model_observations",
                                call.call_id,
                                attempt.number,
                                checksum=payload_checksum(
                                    [o.model_dump(mode="json") for o in attempt.observations]
                                ),
                            )
                        need(
                            "historical_authorization",
                            "model_send_authorization",
                            call.call_id,
                            attempt.number,
                        )
                        if attempt.authorization is not None:
                            have(
                                "historical_authorization",
                                "model_send_authorization",
                                call.call_id,
                                attempt.number,
                                checksum=payload_checksum(
                                    attempt.authorization.model_dump(mode="json")
                                ),
                            )
                        need("original_objects", "model_input", call.call_id, attempt.number)
                        if attempt.input is not None:
                            have(
                                "original_objects",
                                "model_input",
                                call.call_id,
                                attempt.number,
                                checksum=attempt.input.evidence_checksum,
                            )
                    for observation in attempt.observations:
                        both(
                            "model_receipts",
                            "model_receipt",
                            call.call_id,
                            attempt.number,
                            observation.receipt_id,
                            checksum=observation.receipt_checksum,
                        )
                        both(
                            "original_objects",
                            "model_observation",
                            observation.evidence_id,
                            checksum=observation.evidence_checksum,
                        )
            if models.unresolved_cognition:
                gaps["model_calls"].add("native_cognition_inventory_unresolved")
            # Model DTO has no independent complete SQL row-inventory checksum.
            # An empty returned list cannot silently establish a no-model proof.
            if not models.calls:
                for name in ("model_calls", "model_attempts", "model_sends", "model_receipts"):
                    if (
                        closed
                        and models.sql_source_checksum is not None
                        and not models.unresolved_cognition
                    ):
                        zero[name] = (native_stamp, models.sql_source_checksum)
                    else:
                        gaps[name].add("original_model_zero_inventory_basis_unavailable")
            for registration in capabilities.registrations:
                both(
                    "capability_registrations",
                    "capability_registration",
                    registration.registration_id,
                    checksum=payload_checksum(registration.model_dump(mode="json")),
                )
                for capability_attempt in registration.attempts:
                    both(
                        "capability_registrations",
                        "capability_attempt",
                        registration.registration_id,
                        capability_attempt.attempt_id,
                        checksum=payload_checksum(capability_attempt.model_dump(mode="json")),
                    )
                for result in registration.results:
                    need(
                        "capability_results",
                        "capability_result",
                        result.result_id,
                        checksum=result.checksum,
                    )
                    need(
                        "original_objects",
                        "capability_output",
                        result.output.artifact_id,
                        result.output.artifact_version,
                        checksum=result.output.checksum,
                    )
                    have(
                        "original_objects",
                        "capability_output",
                        result.output.artifact_id,
                        result.output.artifact_version,
                        checksum=result.output.checksum,
                    )
                    both("original_objects", "capability_evidence", result.evidence_id)
            for content in contents.contents:
                have(
                    "capability_results",
                    "capability_result",
                    content.result_id,
                    checksum=next(
                        (
                            r.checksum
                            for registration in capabilities.registrations
                            for r in registration.results
                            if r.result_id == content.result_id
                        ),
                        None,
                    ),
                )
            publication_roots = {
                r.registration_id: r.kind
                for r in capabilities.registrations
                if r.kind in {"publication_preview", "publication"}
            }
            if publication_roots != {p.registration_id: p.kind for p in contents.publications}:
                gaps["capability_results"].add("publication_result_graph_inventory_incomplete")
            for proof in contents.publications:
                if proof.verification == "not_sent" and not proof.native_result_recorded:
                    continue
                digest = (
                    proof.parameter_checksum
                    if proof.kind == "publication_preview"
                    else proof.output_checksum
                )
                if (
                    proof.verification != "captured_graph_verified"
                    or not proof.native_result_recorded
                    or proof.evidence_id is None
                    or digest is None
                    or proof.registration_id in contents.pending_publication_registration_ids
                ):
                    gaps["capability_results"].add("publication_result_graph_incomplete")
                    continue
                have(
                    "capability_results",
                    proof.kind,
                    proof.registration_id,
                    proof.evidence_id,
                    checksum=digest,
                )
            for dispatch in capabilities.dispatches:
                both(
                    "capability_dispatches",
                    "capability_dispatch",
                    dispatch.dispatch_id,
                    checksum=dispatch.document_checksum,
                )
                need("historical_authorization", "tool_authorization", dispatch.dispatch_id)
                if dispatch.authorization is not None:
                    have(
                        "historical_authorization",
                        "tool_authorization",
                        dispatch.dispatch_id,
                        checksum=payload_checksum(dispatch.authorization.model_dump(mode="json")),
                    )
            if capabilities.native_activities and not capabilities.registrations:
                gaps["capability_registrations"].add("native_capability_registration_unavailable")
            if any(
                a.dispatch_status in {"not_recorded", "missing_for_recorded_result"}
                for r in capabilities.registrations
                for a in r.attempts
            ):
                gaps["capability_dispatches"].add("capability_dispatch_inventory_incomplete")
            # Actual original capability SQL inventory and closed native source
            # provide an inventory zero basis, never a semantic privacy approval.
            if (
                closed
                and all(
                    r.descendant_histories is not None
                    and not r.descendant_histories.unverified_codes
                    for r in native.runs
                )
                and not any(a.state == "pending" for r in native.runs for a in r.activities)
                and not capabilities.native_activities
                and not capabilities.registrations
                and not capabilities.dispatches
            ):
                for name in (
                    "capability_registrations",
                    "capability_dispatches",
                    "capability_results",
                ):
                    zero[name] = (native_stamp, capabilities.sql_source_checksum)
        if facts.delivery is None:
            gaps["delivery"].add("original_delivery_inventory_unavailable")
        else:
            delivery = facts.delivery
            if delivery.verification == "recorded_graph_verified":
                need("delivery", "task_delivery", native.task_id)
                have(
                    "delivery",
                    "task_delivery",
                    native.task_id,
                    checksum=payload_checksum(delivery.model_dump(mode="json")),
                )
                if delivery.output is not None:
                    both(
                        "original_objects",
                        "delivery_output",
                        delivery.output.artifact_id,
                        delivery.output.artifact_version,
                        checksum=delivery.output.checksum,
                    )
                if delivery.evidence_id is not None:
                    both(
                        "original_objects",
                        "delivery_evidence",
                        delivery.evidence_id,
                        checksum=delivery.evidence_checksum,
                    )
            elif delivery.verification != "not_recorded":
                gaps["delivery"].add("original_delivery_graph_incomplete")
            elif closed and not expected["delivery"]:
                zero["delivery"] = (native_stamp, delivery.sql_source_checksum)
        if journal is None:
            gaps["journal"].add("original_journal_window_unavailable")
        else:
            case = next(c for c in journal.cases if c.task_id == native.task_id)
            for dispatch in contents.capabilities.dispatches if contents else ():
                if dispatch.uses_service_journal:
                    need("journal", "dispatch_journal", dispatch.dispatch_id)
            for request in case.requests:
                have(
                    "journal",
                    "dispatch_journal",
                    request.dispatch_id,
                    checksum=payload_checksum(request.model_dump(mode="json")),
                )
            if (
                journal.service_journal_verification != "all_observed_requests_matched"
                or case.unregistered_native_activities
                or case.unverified_registration_ids
            ):
                gaps["journal"].add("journal_request_attribution_incomplete")
            if (
                not case.requests
                and journal.zero_effects_verification == "exclusive_sources_fenced_and_reconciled"
                and not expected["journal"]
            ):
                zero["journal"] = (
                    journal.original_source_checksum,
                    journal.admission_source_checksum or journal.original_source_checksum,
                )
        # Current receipts do not inventory failed/orphan writes or all actual
        # reads, archival actions and their original permissions.
        gaps["original_objects"].add("failed_orphan_write_inventory_unavailable")
        gaps["historical_authorization"].add(
            "original_read_and_archive_authorization_inventory_unavailable"
        )
    overrides = {}
    if (
        facts is not None
        and plan.profile.endswith(".v2")
        and opening is not None
        and opening.profile.endswith(".v2")
    ):
        if facts.host is not None:
            host = facts.host
            if (
                host.binding.scope,
                host.binding.run_id,
                host.binding.snapshot_checksum,
                host.binding.source_plan_checksum,
                host.binding.window_id,
            ) != (plan.scope, plan.run_id, plan.snapshot_checksum, plan.checksum, plan.window_id):
                raise InvalidMutation(
                    "Native host sources differ from their immutable pre-dispatch plan"
                )
            overrides.update({f.face: f for f in host.faces})
        for window, face, missing_code, rows in (
            (
                facts.objects,
                "original_objects",
                "failed_orphan_write_inventory_unavailable",
                facts.objects.allocations if facts.objects else (),
            ),
            (
                facts.accesses,
                "historical_authorization",
                "original_read_and_archive_authorization_inventory_unavailable",
                facts.accesses.operations if facts.accesses else (),
            ),
        ):
            if window is None:
                continue
            b = window.binding
            if (
                b.runtime.scope,
                b.runtime.run_id,
                b.run_checksum,
                b.round_number,
                b.case_id,
                b.task_id,
                b.runtime.source_plan_checksum,
                b.runtime.window_id,
            ) != (
                plan.scope,
                plan.run_id,
                receipt.checksum,
                assignment.round_number,
                assignment.case_id,
                assignment.task_id,
                plan.checksum,
                plan.window_id,
            ):
                raise InvalidMutation(
                    "Native object/read source window differs from its original case"
                )
            if window.native_operation_ids is None:
                continue
            gaps[face].discard(missing_code)
            gaps[face].update(window.unavailable_codes)
            for operation_id in window.native_operation_ids:
                need(face, "native_operation", operation_id)
            for row in rows:
                have(face, "native_operation", row.operation_id)
            if not window.native_operation_ids and not rows:
                if window.native_inventory_archives:
                    zero[face] = tuple(
                        sorted(
                            {
                                r.reference.artifact.checksum
                                for r in window.native_inventory_archives
                            }
                        )
                    )[:8]
                else:
                    gaps[face].add("independent_native_zero_inventory_unavailable")
    faces = tuple(
        overrides.get(name)
        or _face(name, expected[name], observed[name], gaps[name], zero_basis=zero.get(name, ()))
        for name in SOURCE_FACES
    )
    values = {
        "run_id": str(plan.run_id),
        "run_checksum": receipt.checksum,
        "plan_checksum": plan.checksum,
        "round_number": assignment.round_number,
        "case_id": assignment.case_id,
        "task_id": str(assignment.task_id),
        "faces": [face.model_dump(mode="json") for face in faces],
        "privacy": "not_established",
    }
    return EvaluationCasePrivacySources.model_validate(
        {**values, "source_checksum": privacy_source_checksum(values)}
    )


def _run_inputs(
    snapshot: EvaluationRunSnapshot,
    receipt: EvaluationRunReceipt,
    journal: EvaluationJournalReconciliation | None,
) -> tuple[
    EvaluationRunSnapshot,
    EvaluationRunReceipt,
    EvaluationPrivacyPlan,
    EvaluationJournalReconciliation | None,
    EvaluationPrivacyOpening | None,
]:
    snapshot = EvaluationRunSnapshot.model_validate(snapshot.model_dump())
    receipt = EvaluationRunReceipt.model_validate(receipt.model_dump())
    plan = compile_run_privacy_plan(snapshot)
    if (
        receipt.run_id != snapshot.run_id
        or receipt.checksum != payload_checksum(snapshot.model_dump(mode="json"))
        or {(a.round, a.case_id, a.task_id, a.input_digest) for a in receipt.tasks}
        != {(a.round_number, a.case_id, a.task_id, a.input_digest) for a in plan.assignments}
    ):
        raise InvalidMutation(
            "Privacy sources require the original deterministic full Task assignment"
        )
    if journal is not None:
        journal = EvaluationJournalReconciliation.model_validate(journal.model_dump())
        unstarted = set(journal.unstarted_task_ids)
        if (
            (journal.closing.run_id, journal.closing.run_checksum)
            != (
                snapshot.run_id,
                receipt.checksum,
            )
            or not unstarted <= {a.task_id for a in plan.assignments}
            or {(c.round_number, c.case_id, c.task_id) for c in journal.cases}
            != {
                (a.round_number, a.case_id, a.task_id)
                for a in plan.assignments
                if a.task_id not in unstarted
            }
        ):
            raise InvalidMutation("Privacy journal omits or substitutes original assignments")
    opening: EvaluationPrivacyOpening | None = getattr(snapshot, "privacy_opening", None)
    if opening is not None:
        opening = EvaluationPrivacyOpening.model_validate(opening.model_dump())
        if opening.captured_at > receipt.created_at:
            raise InvalidMutation("Privacy opening was not captured before original Run creation")
    return snapshot, receipt, plan, journal, opening


def _case_inputs(
    snapshot: EvaluationRunSnapshot,
    receipt: EvaluationRunReceipt,
    plan: EvaluationPrivacyPlan,
    facts: PrivacyCaseSourceFacts,
) -> tuple[PrivacyPlanAssignment, PrivacyCaseSourceFacts]:
    facts = PrivacyCaseSourceFacts(
        EvaluationCaseNativeSources.model_validate(facts.native.model_dump()),
        EvaluationCaseContentSources.model_validate(facts.contents.model_dump())
        if facts.contents
        else None,
        EvaluationCaseDeliverySources.model_validate(facts.delivery.model_dump())
        if facts.delivery
        else None,
        EvaluationCasePreparationSources.model_validate(facts.preparations.model_dump())
        if facts.preparations
        else None,
        tuple(
            NativeHistoryMemberSummary.model_validate(raw.model_dump())
            for raw in facts.history_members
        ),
        HostPrivacySources.model_validate(facts.host.model_dump()) if facts.host else None,
        PrivacyObjectWindow.model_validate(facts.objects.model_dump()) if facts.objects else None,
        PrivacyReadArchiveWindow.model_validate(facts.accesses.model_dump())
        if facts.accesses
        else None,
    )
    assignment = next((a for a in plan.assignments if a.task_id == facts.native.task_id), None)
    if assignment is None or (
        facts.native.round_number,
        facts.native.case_id,
        facts.native.runs[0].target.input_digest,
    ) != (assignment.round_number, assignment.case_id, assignment.input_digest):
        raise InvalidMutation("Privacy sources duplicate or substitute original case assignments")
    _bound_case(snapshot, receipt, facts)
    return assignment, facts


def compile_case_privacy_sources(
    snapshot: EvaluationRunSnapshot,
    receipt: EvaluationRunReceipt,
    facts: PrivacyCaseSourceFacts,
    *,
    journal: EvaluationJournalReconciliation | None = None,
) -> EvaluationCasePrivacySources:
    """Compile one current case after validating the full immutable Run inventory."""
    snapshot, receipt, plan, journal, opening = _run_inputs(snapshot, receipt, journal)
    assignment, facts = _case_inputs(snapshot, receipt, plan, facts)
    return _compile_case(plan, receipt, assignment, facts, journal, opening)


def compile_privacy_sources(
    snapshot: EvaluationRunSnapshot,
    receipt: EvaluationRunReceipt,
    cases: tuple[PrivacyCaseSourceFacts, ...],
    *,
    journal: EvaluationJournalReconciliation | None = None,
) -> EvaluationRunPrivacySources:
    snapshot, receipt, plan, journal, opening = _run_inputs(snapshot, receipt, journal)
    originals: dict[UUID, PrivacyCaseSourceFacts] = {}
    for facts in cases:
        assignment, facts = _case_inputs(snapshot, receipt, plan, facts)
        if assignment.task_id in originals:
            raise InvalidMutation(
                "Privacy sources duplicate or substitute original case assignments"
            )
        originals[assignment.task_id] = facts
    compiled = tuple(
        _compile_case(plan, receipt, a, originals.get(a.task_id), journal, opening)
        for a in plan.assignments
    )
    values: dict[str, Any] = {
        "plan": plan.model_dump(mode="json"),
        "run_checksum": receipt.checksum,
        "opening": opening.model_dump(mode="json") if opening else None,
        "cases": [c.model_dump(mode="json") for c in compiled],
        "compiler_checksum": privacy_sources_compiler_checksum(),
        "privacy": "not_established",
    }
    return EvaluationRunPrivacySources.model_validate(
        {**values, "source_checksum": privacy_source_checksum(values)}
    )
