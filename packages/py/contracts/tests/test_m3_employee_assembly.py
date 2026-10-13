from __future__ import annotations

import copy
import hashlib
from typing import Any
from uuid import UUID

import pytest
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateView,
    AssemblyDraftSnapshot,
    ReleaseDependencyManifest,
    assembly_bytes,
)
from pydantic import ValidationError


def snapshot() -> dict[str, Any]:
    scope = {
        "tenant_id": str(UUID(int=1)),
        "organization_id": str(UUID(int=2)),
        "workspace_id": None,
    }
    refs = {}
    nodes = []
    schema = {"type": "object", "description": "合成契约"}
    schema_sha = hashlib.sha256(assembly_bytes(schema)).hexdigest()
    for number, kind in enumerate(
        (
            "position",
            "workflow",
            "skill",
            "model_policy",
            "autonomy_policy",
            "memory_policy",
            "data_scope_policy",
            "prompt",
            "permission_policy",
        ),
        10,
    ):
        ref = {
            "kind": kind,
            "object_id": str(UUID(int=number)),
            "version": 1,
            "checksum": "a" * 64,
            "schema_version": 1,
            "scope": scope,
        }
        dep = {
            "reference": ref,
            "binding_id": "synthetic.contract.v1" if kind in {"workflow", "skill"} else None,
            "implementation_digest": "b" * 64 if kind in {"workflow", "skill"} else None,
            "input_schema_checksum": schema_sha if kind in {"workflow", "skill"} else None,
            "output_schema_checksum": schema_sha if kind in {"workflow", "skill"} else None,
        }
        refs[kind] = dep
        nodes.append({"descriptor": dep, "dependencies": []})
    content = {
        "schema_version": 1,
        "position": refs["position"]["reference"],
        "responsibilities": ["分析合成文本"],
        "prohibited_goals": ["禁止越权"],
        "escalation_rules": [],
        "workflow": refs["workflow"],
        "skills": [refs["skill"]],
        "tools": [],
        "connectors": [],
        "environments": [],
        "knowledge": [],
        "permission_policies": [refs["permission_policy"]["reference"]],
    }
    for kind in ("model_policy", "autonomy_policy", "memory_policy", "data_scope_policy", "prompt"):
        content[kind] = refs[kind]["reference"]
    manifest = {"schema_version": 2, "scope": scope, "nodes": nodes}
    return {
        "schema_version": 2,
        "source_kind": "assembly",
        "scope": scope,
        "employee_id": str(UUID(int=3)),
        "release_version": 2,
        "draft_id": str(UUID(int=4)),
        "draft_revision": 1,
        "draft_checksum": "c" * 64,
        "employee": {
            "employee_id": str(UUID(int=3)),
            "principal_id": str(UUID(int=5)),
            "business_key": "synthetic",
            "display_name": "合成员工",
            "owner_principal_id": str(UUID(int=6)),
        },
        "content": content,
        "workflow": {
            "type": "SyntheticWorkflow",
            "build_id": "synthetic-v1",
            "contract_version": 1,
        },
        "input_schema": schema,
        "output_schema": schema,
        "policy_references": [f"{UUID(int=18)}:1"],
        "dependency_manifest": manifest,
        "dependency_checksum": hashlib.sha256(assembly_bytes(manifest)).hexdigest(),
    }


def test_candidate_bytes_and_partial_draft_are_distinct() -> None:
    body = snapshot()
    parsed = AssembledReleaseSnapshot.model_validate(body)
    assert assembly_bytes(parsed.model_dump(mode="json")) == assembly_bytes(body)
    assert "合成员工".encode() in assembly_bytes(body)
    draft = {
        "scope": body["scope"],
        "draft_id": body["draft_id"],
        "revision": 1,
        "employee": body["employee"],
        "content": {"position": body["content"]["position"]},
    }
    partial = AssemblyDraftSnapshot.model_validate(draft)
    assert partial.content.model_policy is None and partial.content.skills == ()
    body["content"] = partial.content.model_dump(mode="json")
    with pytest.raises(ValidationError, match="boundaries"):
        AssembledReleaseSnapshot.model_validate(body)


@pytest.mark.parametrize("damage", [None, "same_principal", "nil_context", "checksum", "passed"])
def test_candidate_receipt_requires_separate_identity_and_authentic_snapshot(
    damage: str | None,
) -> None:
    body = snapshot()
    value = {
        "release_id": str(UUID(int=100)),
        "snapshot": body,
        "checksum": hashlib.sha256(assembly_bytes(body)).hexdigest(),
        "evaluation_context_id": str(UUID(int=101)),
        "evaluation_principal_id": str(UUID(int=102)),
        "evaluation_workspace_id": str(UUID(int=103)),
    }
    if damage == "same_principal":
        value["evaluation_principal_id"] = body["employee"]["principal_id"]
    elif damage == "nil_context":
        value["evaluation_context_id"] = str(UUID(int=0))
    elif damage == "checksum":
        value["checksum"] = "0" * 64
    elif damage == "passed":
        value["publication_state"] = "published"
    if damage is None:
        parsed = AssemblyCandidateView.model_validate(value)
        assert (
            parsed.evaluation_state == "not_started" and parsed.publication_state == "not_published"
        )
    else:
        with pytest.raises(ValidationError):
            AssemblyCandidateView.model_validate(value)


@pytest.mark.parametrize(
    "damage",
    ["employee", "root", "pin", "cycle", "edge", "policy", "sha", "float", "scope", "unknown"],
)
def test_candidate_rejects_corrupted_contracts(damage: str) -> None:
    body = copy.deepcopy(snapshot())
    nodes = body["dependency_manifest"]["nodes"]
    if damage == "employee":
        body["employee"]["principal_id"] = str(UUID(int=0))
    elif damage == "root":
        nodes.pop(2)
    elif damage == "pin":
        added = copy.deepcopy(nodes[0])
        added["descriptor"]["reference"]["version"] = 2
        nodes.append(added)
    elif damage == "cycle":
        nodes[0]["dependencies"] = [nodes[1]["descriptor"]]
        nodes[1]["dependencies"] = [nodes[0]["descriptor"]]
    elif damage == "edge":
        missing = copy.deepcopy(nodes[1]["descriptor"])
        missing["reference"]["checksum"] = "0" * 64
        nodes[0]["dependencies"] = [missing]
    elif damage == "policy":
        body["policy_references"] = [f"{UUID(int=999)}:1"]
    elif damage == "sha":
        body["input_schema"] = {"type": "object", "description": "changed"}
    elif damage == "float":
        body["input_schema"]["minimum"] = 1.5
    elif damage == "scope":
        nodes[0]["descriptor"]["reference"]["scope"] = {
            **body["scope"],
            "organization_id": str(UUID(int=99)),
        }
    else:
        body["permission_allowed"] = True
    if damage != "float":
        body["dependency_checksum"] = hashlib.sha256(
            assembly_bytes(body["dependency_manifest"])
        ).hexdigest()
    with pytest.raises((ValidationError, ValueError)):
        AssembledReleaseSnapshot.model_validate(body)


def test_longest_path_limit_survives_memoized_short_paths() -> None:
    body = snapshot()
    nodes = []
    for number in range(26):
        dep = copy.deepcopy(body["dependency_manifest"]["nodes"][0]["descriptor"])
        dep["reference"]["object_id"] = str(UUID(int=100 + number))
        nodes.append({"descriptor": dep, "dependencies": []})
    for number in range(25):
        nodes[number]["dependencies"] = [nodes[number + 1]["descriptor"]]
    # Visit leaves first, so a mere visited-set would accidentally bypass depth checking.
    body["dependency_manifest"]["nodes"] = list(reversed(nodes))
    with pytest.raises(ValidationError, match="depth limit"):
        ReleaseDependencyManifest.model_validate(body["dependency_manifest"])
