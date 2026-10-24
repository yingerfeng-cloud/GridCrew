"""Read actual completed Worker stamps without treating them as release identities."""

from temporalio.api.history.v1 import HistoryEvent


def completed_worker_build(event: HistoryEvent) -> str:
    """The caller must already bind this event to the exact scoped native History."""
    if not event.HasField("workflow_task_completed_event_attributes"):
        raise ValueError("Native Worker observation requires a completed Workflow Task")
    build = event.workflow_task_completed_event_attributes.worker_version.build_id
    if not build or len(build) > 256 or any(ord(c) < 32 or ord(c) == 127 for c in build):
        raise ValueError("Native Worker build stamp is missing or outside its metadata bound")
    return build
