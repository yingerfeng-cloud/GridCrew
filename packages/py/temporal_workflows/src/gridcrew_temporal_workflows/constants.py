"""Stable Temporal type and task queue names."""

SMOKE_WORKFLOW_NAME = "GridCrewPlatformSmokeWorkflow"
TOOL_ACTIVITY_NAME = "gridcrew.platform.smoke.probe_postgresql"
ARTIFACT_ACTIVITY_NAME = "gridcrew.platform.smoke.round_trip_object"

AGENT_TASK_QUEUE = "gridcrew.platform.smoke"
TOOL_TASK_QUEUE = "gridcrew.tool.default"
ARTIFACT_TASK_QUEUE = "gridcrew.artifact.default"
