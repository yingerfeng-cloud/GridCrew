"""Finite pre-b471 descriptor decoding; archived source is inert proof, never executable code."""

import hashlib
from collections.abc import Mapping
from dataclasses import replace
from importlib.resources import files

from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import AssetKind, DependencyDescriptor, payload_checksum
from gridcrew_domain.registry import DeploymentBinding

from gridcrew_application.agent_decisions import AgentCapabilityContract
from gridcrew_application.platform import InvalidMutation

_ARCHIVE = "historical_descriptors_pre_b471.json"
_ARCHIVE_SHA256 = "3b755911e9daadc16e37d65df87b7fc9a3493d0cee9c59c0ffb4ffa17e6b8041"
_IDS = frozenset(
    {
        "gridcrew.m3.artifact.inspect.tool.v1",
        "gridcrew.m3.file.verify.skill.v1",
        "gridcrew.m3.document.read.tool.v1",
        "gridcrew.m3.document.cite.skill.v1",
        "gridcrew.m3.document.facts.skill.v1",
    }
)


def archived_bindings() -> tuple[DeploymentBinding, ...]:
    with files("gridcrew_contracts").joinpath(_ARCHIVE).open("rb") as stream:
        raw = stream.read(131073)
    if len(raw) > 131072:
        raise InvalidMutation("Historical descriptor archive exceeds its compiled bound")
    if hashlib.sha256(raw).hexdigest() != _ARCHIVE_SHA256:
        raise InvalidMutation("Historical descriptor archive is not the compiled original")
    value = decode_json(raw, max_bytes=131072)
    # The literal hash pins the entire trusted shape, including every exact schema
    # and closure. Individual source and implementation checks remain explicit.
    assert isinstance(value, dict)
    sources, records = value["sources"], value["bindings"]
    assert isinstance(sources, dict) and isinstance(records, list)
    for source in sources.values():
        assert isinstance(source, dict) and isinstance(source["source_utf8"], str)
        if hashlib.sha256(source["source_utf8"].encode()).hexdigest() != source["sha256"]:
            raise InvalidMutation("Historical descriptor source bytes differ")
    result = []
    for record in records:
        assert isinstance(record, dict) and isinstance(record["binding"], dict)
        data, closure = record["binding"], record["sources"]
        assert isinstance(closure, list)
        hashed = []
        for item in closure:
            assert isinstance(item, dict) and isinstance(item["archive_path"], str)
            source = sources[item["archive_path"]]
            assert isinstance(source, dict)
            if source["sha256"] != item["sha256"]:
                raise InvalidMutation("Historical descriptor closure source differs")
            hashed.append({"path": item["path"], "sha256": item["sha256"]})
        if (
            payload_checksum({"binding_id": data["binding_id"], "sources": hashed})
            != data["implementation_digest"]
        ):
            raise InvalidMutation("Historical descriptor implementation proof differs")
        result.append(
            DeploymentBinding(
                AssetKind(str(data["kind"])),
                str(data["binding_id"]),
                str(data["implementation_digest"]),
                str(data["input_schema_checksum"]),
                str(data["output_schema_checksum"]),
            )
        )
    if {b.binding_id for b in result} != _IDS or len(result) != len(_IDS):
        raise InvalidMutation("Historical descriptor inventory differs")
    return tuple(result)


def archived_contracts(
    current: tuple[AgentCapabilityContract, ...],
) -> tuple[AgentCapabilityContract, ...]:
    """Only schemas still independently compiled exactly may decode an archived identity."""
    available = {(c.binding.kind, c.binding.binding_id): c for c in current}
    result = []
    for binding in archived_bindings():
        typed = available.get((binding.kind, binding.binding_id))
        if typed is None:
            continue
        if (typed.effect, typed.tool_operations) != ("read", 1):
            raise InvalidMutation("Historical descriptor requires its fixed read-only effect/count")
        if (typed.binding.input_schema_checksum, typed.binding.output_schema_checksum) != (
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ):
            raise InvalidMutation("Historical descriptor has no exact compiled typed schema")
        result.append(replace(typed, binding=binding))
    return tuple(result)


def historical_contract(
    descriptor: DependencyContract | DependencyDescriptor,
    current: Mapping[tuple[AssetKind, str], AgentCapabilityContract],
) -> AgentCapabilityContract | None:
    for candidate in archived_contracts(tuple(current.values())):
        b = candidate.binding
        if (
            AssetKind(descriptor.reference.kind),
            descriptor.binding_id,
            descriptor.implementation_digest,
            descriptor.input_schema_checksum,
            descriptor.output_schema_checksum,
        ) == (
            b.kind,
            b.binding_id,
            b.implementation_digest,
            b.input_schema_checksum,
            b.output_schema_checksum,
        ):
            return candidate
    return None


def historical_descriptor_verifier_checksum() -> str:
    archived_bindings()  # Refuse missing/tampered archive before reporting a current verifier pin.
    return payload_checksum(
        {
            "archive_sha256": _ARCHIVE_SHA256,
            **{
                name: hashlib.sha256(
                    files("gridcrew_application").joinpath(name).read_bytes()
                ).hexdigest()
                for name in (
                    "historical_descriptors.py",
                    "historical_model_messages.py",
                    "model_messages.py",
                )
            },
        }
    )
