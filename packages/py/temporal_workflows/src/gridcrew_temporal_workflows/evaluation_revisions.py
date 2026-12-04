"""Read the causal input chain in History; no input values, live permit or verdict."""

from gridcrew_contracts.evaluation_native import (
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
    NativeActivityFact,
    NativeCheckpointFact,
    NativeCognitionFact,
    NativeDeliveryFact,
    NativePlanFact,
    NativePreparationFact,
    NativePublicationPreviewFact,
    NativeRestoreFact,
    NativeResumeFact,
    NativeStepFact,
)
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation


class EvaluationInputHistory:
    def __init__(self, target: EvaluationNativeTarget, request: TaskWorkflowInput) -> None:
        self.target, self.request = target, request
        self.bootstrap: TaskAgentBootstrap | None = None
        self.checkpoint: TaskAgentContinuation | None = None
        self.ready_after = 0

    def _same_task(self, request: TaskWorkflowInput) -> None:
        if request.model_copy(update={"projection_sequence": None}) != self.request.model_copy(
            update={"projection_sequence": None}
        ):
            raise EvaluationNativeUnavailable("evaluation.native.revision_task_mismatch")

    def check(self, fact: NativeActivityFact | None, scheduled: int, completed: int | None) -> None:
        if fact is None:
            return
        if scheduled <= self.ready_after:
            raise EvaluationNativeUnavailable("evaluation.native.revision_causality_mismatch")
        if isinstance(fact, (NativePreparationFact, NativeRestoreFact)):
            if isinstance(fact, NativeRestoreFact):
                self._same_task(fact.request)
                if self.request.agent_continuation is None:
                    raise EvaluationNativeUnavailable("evaluation.native.restore_without_reference")
            elif self.request.agent_continuation is not None:
                raise EvaluationNativeUnavailable("evaluation.native.preparation_replaced_restore")
            if fact.result is not None and fact.result.agent is not None:
                if self.bootstrap is not None or completed is None:
                    raise EvaluationNativeUnavailable("evaluation.native.preparation_replaced")
                bootstrap = fact.result.agent
                if isinstance(fact, NativeRestoreFact):
                    ref = self.request.agent_continuation
                    assert ref is not None
                    if (
                        bootstrap.inputs.context.input_revision,
                        bootstrap.inputs.context.input_digest,
                        bootstrap.inputs.deadline,
                    ) != (ref.input_revision, ref.input_digest, ref.deadline):
                        raise EvaluationNativeUnavailable(
                            "evaluation.native.restore_input_mismatch"
                        )
                self.bootstrap, self.ready_after = bootstrap, completed
            return
        if isinstance(fact, NativeResumeFact):
            self._same_task(fact.request.request)
            if self.bootstrap is None or fact.request.previous != self.bootstrap:
                raise EvaluationNativeUnavailable("evaluation.native.resume_predecessor_mismatch")
            if fact.result is not None:
                fact.request.validate_bootstrap(fact.result)
                if completed is None:
                    raise EvaluationNativeUnavailable("evaluation.native.resume_not_completed")
                self.bootstrap, self.ready_after = fact.result, completed
                c = fact.result.inputs.context
                self.target = self.target.model_copy(
                    update={"input_digest": c.input_digest, "input_revision": c.input_revision}
                )
            return
        if isinstance(fact, NativeCheckpointFact):
            self._same_task(fact.request.request)
            if self.bootstrap is None or fact.request.bootstrap != self.bootstrap:
                raise EvaluationNativeUnavailable(
                    "evaluation.native.checkpoint_predecessor_mismatch"
                )
            if fact.result is not None:
                ref, c = fact.result, self.bootstrap.inputs.context
                if self.checkpoint is not None or (
                    ref.run_generation,
                    ref.parent_run_id,
                    ref.input_revision,
                    ref.input_digest,
                    ref.deadline,
                ) != (
                    c.run_generation + 1,
                    self.target.run_id,
                    c.input_revision,
                    c.input_digest,
                    self.bootstrap.inputs.deadline,
                ):
                    raise EvaluationNativeUnavailable(
                        "evaluation.native.checkpoint_result_mismatch"
                    )
                self.checkpoint = ref
            return
        if isinstance(
            fact,
            (
                NativeCognitionFact,
                NativePlanFact,
                NativeStepFact,
                NativeDeliveryFact,
                NativePublicationPreviewFact,
            ),
        ):
            inputs = (
                fact.inputs
                if isinstance(fact, NativeCognitionFact)
                else fact.request.inputs
                if isinstance(fact, NativePlanFact)
                else fact.request.opening.decision.inputs
                if isinstance(fact, NativePublicationPreviewFact)
                else fact.request.decision.inputs
            )
            # Unknown/failed preparation remains a recorded unknown source. It cannot
            # authorize a revision: resume/checkpoint above require the actual bootstrap.
            if self.bootstrap is not None and inputs != self.bootstrap.inputs:
                raise EvaluationNativeUnavailable("evaluation.native.prepared_input_mismatch")
