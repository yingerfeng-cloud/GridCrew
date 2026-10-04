"""Pure conversion at the declared contracts/domain dependency boundary."""

from gridcrew_contracts.assembly import AssemblyDraftContract, AssetVersionContract
from gridcrew_domain.assembly import (
    AssemblyDraftRevision,
    AssetKind,
    AssetScope,
    AssetVersionReference,
    DependencyDescriptor,
)


def asset_reference_from_contract(reference: AssetVersionContract) -> AssetVersionReference:
    return AssetVersionReference(
        AssetKind(reference.kind),
        AssetScope(
            reference.scope.tenant_id,
            reference.scope.organization_id,
            reference.scope.workspace_id,
        ),
        reference.object_id,
        reference.version,
        reference.checksum,
        reference.schema_version,
    )


def draft_from_contract(draft: AssemblyDraftContract) -> AssemblyDraftRevision:
    return AssemblyDraftRevision(
        AssetScope(draft.scope.tenant_id, draft.scope.organization_id, draft.scope.workspace_id),
        draft.draft_id,
        draft.employee_id,
        draft.editor_principal_id,
        draft.revision,
        asset_reference_from_contract(draft.position),
        draft.responsibilities,
        tuple(
            DependencyDescriptor(
                asset_reference_from_contract(item.reference),
                item.binding_id,
                item.implementation_digest,
                item.input_schema_checksum,
                item.output_schema_checksum,
            )
            for item in draft.dependencies
        ),
        draft.schema_version,
    )
