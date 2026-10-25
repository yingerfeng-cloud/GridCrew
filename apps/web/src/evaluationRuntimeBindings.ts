import type { components } from "@gridcrew/contracts";

type RuntimeBindings = components["schemas"]["EvaluationRuntimeBindingPin"];

// The server owns this fixed profile; this is never a user-provided source mapping.
const APPROVAL_DOCUMENT_BINDINGS: Readonly<RuntimeBindings> = Object.freeze({
  profile_key: "gridcrew.m3.synthetic.runtime-bindings.s09-publication.v1",
  checksum: "117eef7ae610e2add69f7f750a3d34a276cee06098a0820cbe6f387b2c8e7254",
});

export function approvalDocumentBindings(): RuntimeBindings {
  return { ...APPROVAL_DOCUMENT_BINDINGS };
}

export function isApprovalDocumentBindings(value: unknown): value is RuntimeBindings {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const binding = value as Record<string, unknown>;
  return (
    Object.keys(binding).length === 2 &&
    Object.hasOwn(binding, "profile_key") &&
    Object.hasOwn(binding, "checksum") &&
    binding.profile_key === APPROVAL_DOCUMENT_BINDINGS.profile_key &&
    binding.checksum === APPROVAL_DOCUMENT_BINDINGS.checksum
  );
}

export function sameEvaluationRuntimeBindings(expected: unknown, actual: unknown): boolean {
  return expected == null
    ? actual == null
    : isApprovalDocumentBindings(expected) && isApprovalDocumentBindings(actual);
}
