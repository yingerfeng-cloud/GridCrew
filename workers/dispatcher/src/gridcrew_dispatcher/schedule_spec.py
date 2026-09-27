"""Compatibility import for the shared frozen Schedule-to-Temporal mapping."""

from gridcrew_temporal_workflows.schedule_spec import (
    temporal_schedule_policy,
    temporal_schedule_spec,
)

__all__ = ["temporal_schedule_policy", "temporal_schedule_spec"]
