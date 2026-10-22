"""Recheck content-free native observations; partial coverage can only fail or be unknown."""

from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryBoundaryObservation,
    NativeHistoryDescendantRun,
    descendant_history_verifier_checksum,
    history_boundary_verifier_checksum,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from pydantic import ValidationError

from gridcrew_application import InvalidMutation


def history_boundary_violation(source: EvaluationCaseNativeSources) -> bool:
    """Known source-bound violations survive missing descendants, never award a pass."""
    try:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
    except ValidationError:
        raise InvalidMutation(
            "Native privacy observation is inconsistent with its source"
        ) from None
    violation = False
    boundary_pin: str | None = None
    descendant_pin: str | None = None
    case_children: set[tuple[str, str, str]] = set()

    def observe(boundary: NativeHistoryBoundaryObservation | None) -> bool:
        nonlocal boundary_pin
        if boundary is None or boundary.verifier_checksum is None:
            return False
        if boundary_pin is None:
            boundary_pin = history_boundary_verifier_checksum()
        if boundary.verifier_checksum != boundary_pin:
            raise InvalidMutation("Native privacy observation uses a different installed verifier")
        # A partial walk may still contain positive evidence, but only when the
        # independent digest binds it to the complete original native sequence.
        return boundary.history_checksum is not None and bool(boundary.violation_codes)

    for run in source.runs:
        violation = observe(run.history_boundary) or violation
        descendants = run.descendant_histories
        if descendants is None:
            continue
        if descendant_pin is None:
            descendant_pin = descendant_history_verifier_checksum()
        if descendants.verifier_checksum != descendant_pin:
            raise InvalidMutation("Descendant collection uses a different installed verifier")
        known: dict[tuple[str, str], NativeHistoryDescendantRun] = {}
        roots = 0
        for child in descendants.runs:
            key = child.workflow_id, child.run_id
            parent_key = child.parent_workflow_id, child.parent_run_id
            original_parent = (run.target.workflow_id, run.target.run_id)
            parent = known.get(parent_key)
            parent_events = (
                run.event_count
                if parent_key == original_parent
                else (parent.observation.event_count if parent is not None else 0)
            )
            if (
                child.namespace != run.target.namespace
                or key in known
                or (child.namespace, *key) in case_children
                or key == original_parent
                or child.initiated_event_id > parent_events
            ):
                raise InvalidMutation("Descendant observations do not belong to this original case")
            if child.previous_run_id is None:
                roots += 1
            else:
                previous = known.get((child.workflow_id, child.previous_run_id))
                if previous is None or (
                    previous.status != "continued_as_new"
                    or (
                        previous.parent_workflow_id,
                        previous.parent_run_id,
                        previous.initiated_event_id,
                    )
                    != (*parent_key, child.initiated_event_id)
                ):
                    raise InvalidMutation("Descendant observations omit their continuation source")
            known[key] = child
            case_children.add((child.namespace, *key))
            violation = observe(child.observation) or violation
        if roots > descendants.expected_child_count:
            raise InvalidMutation("Descendant observations exceed the original child inventory")
    return violation
