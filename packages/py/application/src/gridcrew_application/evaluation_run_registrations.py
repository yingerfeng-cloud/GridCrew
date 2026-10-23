"""Accumulate every continuation-registration input/return using independent starts."""

from gridcrew_contracts.evaluation_native import EvaluationNativeRun, NativeRunRegistrationFact
from gridcrew_contracts.evaluation_run_registrations import HistoryRunRegistrationObservation
from gridcrew_contracts.execution import TaskWorkflowInput

from gridcrew_application import InvalidMutation

_REGISTER = "gridcrew.execution.task.register_continued_run.v1"
_BASE = {"schema_version", "tenant_id", "task_id", "correlation_id", "trace_id"}


class RunRegistrationObserver:
    def __init__(self) -> None:
        self.required = self.satisfied = self.activities = self.requests = self.matched = 0
        self.completed = self.results = self.nulls = 0
        self.violations: set[str] = set()
        self.missing: set[str] = set()

    def observe(
        self,
        run: EvaluationNativeRun,
        expected: TaskWorkflowInput | None,
        base: TaskWorkflowInput | None,
    ) -> None:
        child = run.target.run_generation > 1
        self.required += int(child)
        satisfied = False
        for activity in run.activities:
            fact = activity.fact
            if activity.activity_type != _REGISTER:
                if isinstance(fact, NativeRunRegistrationFact):
                    raise InvalidMutation(
                        "Native run registration has a different Activity contract"
                    )
                continue
            self.activities += 1
            if not child:
                self.violations.add("run_registration_on_initial_run")
            if fact is not None and not isinstance(fact, NativeRunRegistrationFact):
                raise InvalidMutation("Native run registration has a different Activity contract")
            request = fact.request if fact is not None else None
            matches = False
            if request is None:
                self.missing.add("run_registration_request_native_unavailable")
            else:
                self.requests += 1
                if (
                    request.tenant_id,
                    request.task_id,
                    request.run_generation,
                    request.parent_run_id,
                ) != (
                    run.target.tenant_id,
                    run.target.task_id,
                    run.target.run_generation,
                    run.target.parent_run_id,
                ):
                    raise InvalidMutation("Native run registration belongs to another original Run")
                if request.projection_sequence is not None or (
                    base is not None
                    and request.model_dump(mode="json", include=_BASE)
                    != base.model_dump(mode="json", include=_BASE)
                ):
                    self.violations.add("run_registration_request_differs_original")
            if expected is None:
                self.missing.add("run_registration_request_original_unavailable")
            elif request is not None:
                if request.model_dump(mode="json") == expected.model_dump(mode="json"):
                    self.matched += 1
                    matches = True
                else:
                    self.violations.add("run_registration_request_differs_original")
            if activity.state == "completed":
                self.completed += 1
                is_none = fact.result_is_none if fact is not None else None
                if is_none is None:
                    self.missing.add("run_registration_result_native_unavailable")
                else:
                    self.results += 1
                    if is_none:
                        self.nulls += 1
                        satisfied = satisfied or matches
                    else:
                        self.violations.add("run_registration_result_not_null")
        if child and satisfied:
            self.satisfied += 1
        elif child:
            self.missing.add("run_registration_completion_unavailable")

    def result(self) -> HistoryRunRegistrationObservation:
        return HistoryRunRegistrationObservation.model_validate(
            {
                "required_run_count": self.required,
                "satisfied_run_count": self.satisfied,
                "activity_count": self.activities,
                "request_observed_count": self.requests,
                "request_matched_count": self.matched,
                "completed_count": self.completed,
                "result_observed_count": self.results,
                "null_result_count": self.nulls,
                "status": "differs_original"
                if self.violations
                else "not_recheckable"
                if self.missing
                else "not_applicable"
                if not self.required and not self.activities
                else "verified",
                "violation_codes": tuple(sorted(self.violations)),
                "unverified_codes": tuple(sorted(self.missing)),
            }
        )
