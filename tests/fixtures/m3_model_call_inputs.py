"""Structural software inputs; no real Task, artifact, budget or model call references."""

from datetime import UTC, datetime
from uuid import uuid4

from gridcrew_contracts.gateways import ModelCallInputs


def inputs() -> ModelCallInputs:
    tenant, org, workspace, owner, release, policy, actor, artifact = (uuid4() for _ in range(8))
    scope = {"tenant_id": tenant, "organization_id": org, "workspace_id": workspace}
    return ModelCallInputs.model_validate(
        {
            "context": {
                "scope": scope,
                "owner_type": "task",
                "owner_id": owner,
                "release": {
                    "kind": "employee_release",
                    "scope": scope,
                    "object_id": release,
                    "version": 2,
                    "checksum": "a" * 64,
                },
                "purpose": "sandbox",
                "input_revision": 1,
                "input_digest": "b" * 64,
                "run_generation": 1,
                "logical_step": "understand.goal",
                "actor_principal_id": actor,
                "correlation_id": uuid4(),
            },
            "policy": {
                "kind": "model_policy",
                "scope": scope,
                "object_id": policy,
                "version": 1,
                "checksum": "c" * 64,
            },
            "operation": "understand",
            "input_references": [
                {"artifact_id": artifact, "artifact_version": 1, "checksum": "d" * 64}
            ],
            "output_contract": {
                "schema_key": "decision.v1",
                "schema_version": 1,
                "checksum": "e" * 64,
            },
            "deadline": datetime(2026, 10, 13, 8, tzinfo=UTC),
            "max_input_tokens": 8000,
            "max_output_tokens": 2000,
        }
    )
