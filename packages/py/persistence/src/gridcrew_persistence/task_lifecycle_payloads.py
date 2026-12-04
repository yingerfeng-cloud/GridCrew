"""Canonical original lifecycle payload, including an optional bounded M3 disposition."""

import hashlib
import json

from gridcrew_application import ResourceConflict
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionSelection

from gridcrew_persistence.models import Task, TaskCommand


def validate_lifecycle_payload(
    command: TaskCommand, task: Task
) -> TaskPublicationResolutionSelection | None:
    keys = {"reason", "expected_projection_version"}
    if (
        command.command_type == "resume_compensation"
        and "publication_resolution" in command.payload
    ):
        keys.add("publication_resolution")
    digest = hashlib.sha256(
        json.dumps(
            {
                "task_id": str(task.id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "command_type": command.command_type,
                "command_id": str(command.command_id),
                "actor_id": str(command.actor_id),
                "payload": command.payload,
            },
            default=str,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    ).hexdigest()
    if (
        digest != command.payload_hash
        or set(command.payload) != keys
        or type(command.payload["expected_projection_version"]) is not int
    ):
        raise ResourceConflict("lifecycle command digest or payload is invalid")
    return (
        TaskPublicationResolutionSelection.model_validate(command.payload["publication_resolution"])
        if "publication_resolution" in keys
        else None
    )
