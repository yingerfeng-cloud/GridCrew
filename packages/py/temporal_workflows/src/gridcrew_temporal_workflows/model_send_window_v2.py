"""Opt-in remaining-time model transport, preserving the deployed Workflow sources.

All Activity, Query, Describe, cancellation, and retry checks remain in the original
native verifier. Only its returned transport-window profile is versioned here.
"""

from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelNativeSendWindow
from temporalio import activity

from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier


class RemainingTemporalModelExecutionVerifier(TemporalModelExecutionVerifier):
    @staticmethod
    def _window(
        binding: ModelExecutionBinding, request: ModelCallRequest, info: activity.Info
    ) -> ModelNativeSendWindow:
        original = TemporalModelExecutionVerifier._window(binding, request, info)
        return ModelNativeSendWindow.model_validate(
            {**original.model_dump(), "profile": "gridcrew.model.native-send-window.v2"}
        )
