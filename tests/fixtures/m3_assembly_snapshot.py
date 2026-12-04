"""Pure structural assembly fixture; not a registered or deployed candidate."""

import hashlib
from typing import Any
from uuid import UUID

from gridcrew_contracts.employee_assembly import assembly_bytes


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
