"""Software checks for the approved pure assembly scope, with synthetic identities."""

from dataclasses import FrozenInstanceError, replace
from uuid import UUID

import pytest
from gridcrew_domain.assembly import (
    AssemblyDraftRevision,
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.entities import ConcurrentModification

SCOPE = AssetScope(UUID(int=1), UUID(int=2), UUID(int=3))


def reference(kind: AssetKind, object_number: int = 4) -> AssetVersionReference:
    return AssetVersionReference(kind, SCOPE, UUID(int=object_number), 1, "a" * 64)


def draft() -> AssemblyDraftRevision:
    return AssemblyDraftRevision(
        SCOPE, UUID(int=5), UUID(int=6), UUID(int=7), 1, reference(AssetKind.POSITION)
    )


@pytest.mark.parametrize("version", [0, -1, True, 1.5, "1"])
def test_version_requires_a_positive_integer(version: object) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        replace(reference(AssetKind.SKILL), version=version)  # type: ignore[arg-type]


@pytest.mark.parametrize("checksum", ["A" * 64, "a" * 63, "z" * 64, ""])
def test_reference_requires_a_canonical_sha(checksum: str) -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        replace(reference(AssetKind.SKILL), checksum=checksum)


def test_scope_and_reference_require_real_id_shapes() -> None:
    with pytest.raises(ValueError, match="non-nil"):
        AssetScope(UUID(int=0))
    with pytest.raises(ValueError, match="organization"):
        AssetScope(UUID(int=1), workspace_id=UUID(int=3))
    with pytest.raises(ValueError, match="non-nil"):
        replace(reference(AssetKind.SKILL), object_id=UUID(int=0))


@pytest.mark.parametrize(
    "kind", [AssetKind.SKILL, AssetKind.WORKFLOW, AssetKind.TOOL, AssetKind.CONNECTOR]
)
def test_registry_descriptor_pins_an_implementation(kind: AssetKind) -> None:
    with pytest.raises(ValueError, match="binding"):
        DependencyDescriptor(reference(kind))
    dependency = DependencyDescriptor(reference(kind), "platform.binding.v1", "b" * 64)
    assert dependency.reference.kind is kind
    with pytest.raises(ValueError, match="together"):
        replace(dependency, input_schema_checksum="c" * 64)


def test_policy_descriptor_cannot_describe_a_code_binding() -> None:
    with pytest.raises(ValueError, match="only registry"):
        DependencyDescriptor(reference(AssetKind.MODEL_POLICY), "policy.v1", "b" * 64)


def test_revision_is_immutable_and_rejects_stale_edit() -> None:
    original = draft()
    revised = original.revise(
        expected_revision=1,
        editor_principal_id=UUID(int=8),
        responsibilities=("核验文件",),
        dependencies=(),
    )
    assert original.revision == 1 and original.responsibilities == ()
    assert revised.revision == 2 and revised.editor_principal_id == UUID(int=8)
    assert original.content_checksum != revised.content_checksum
    with pytest.raises(ConcurrentModification):
        revised.revise(
            expected_revision=1,
            editor_principal_id=UUID(int=7),
            responsibilities=(),
            dependencies=(),
        )
    with pytest.raises(FrozenInstanceError):
        original.revision = 2  # type: ignore[misc]


def test_duplicate_and_other_tenant_dependency_descriptors_are_invalid() -> None:
    dependency = DependencyDescriptor(reference(AssetKind.SKILL), "skill.v1", "b" * 64)
    with pytest.raises(ValueError, match="duplicate"):
        replace(draft(), dependencies=(dependency, dependency))
    other = replace(
        dependency, reference=replace(dependency.reference, scope=AssetScope(UUID(int=99)))
    )
    with pytest.raises(ValueError, match="tenant"):
        replace(draft(), dependencies=(other,))


def test_dependency_order_does_not_change_canonical_revision_checksum() -> None:
    first = DependencyDescriptor(reference(AssetKind.SKILL), "skill.v1", "b" * 64)
    second = DependencyDescriptor(reference(AssetKind.TOOL, 9), "tool.v1", "c" * 64)
    left = replace(draft(), dependencies=(first, second))
    right = replace(draft(), dependencies=(second, first))
    assert left.content_checksum == right.content_checksum
    assert left.content_checksum == payload_checksum(left.to_payload())


@pytest.mark.parametrize("responsibilities", [(" ",), (" padded",), ("x" * 1001,), ("x",) * 65])
def test_draft_content_bounds(responsibilities: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="responsibilities"):
        replace(draft(), responsibilities=responsibilities)
