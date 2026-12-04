"""Explicit immutable policy facts for current writer tests; legacy fixtures stay ungoverned."""

from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, RuntimePolicySnapshot
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_model_messages import MessageFixture


def pin_autonomy(fixture: MessageFixture) -> RuntimePolicyVersionRecord:
    ref = fixture.body["content"]["autonomy_policy"]
    snapshot = RuntimePolicySnapshot.model_validate(
        {
            "kind": "autonomy_policy",
            "object_id": ref["object_id"],
            "version": ref["version"],
            "scope": ref["scope"],
            "definition": AutonomyPolicyDefinition(
                name="software-only exact autonomy",
                maximum_level="L2",
                max_steps=5,
                max_model_calls=3,
                max_tool_operations=2,
                max_automatic_seconds=90,
            ).model_dump(mode="json"),
        }
    )
    policy = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    fixture.autonomy_policy = policy
    ref["checksum"] = policy.checksum
    return policy
