import type { components } from "@gridcrew/contracts";

type RuntimeBindings = components["schemas"]["EvaluationRuntimeBindingPin"];

// The server owns this fixed profile; this is never a user-provided source mapping.
const APPROVAL_DOCUMENT_BINDINGS: Readonly<RuntimeBindings> = Object.freeze({
  profile_key: "gridcrew.m3.synthetic.runtime-bindings.s09-publication.v1",
  checksum: "117eef7ae610e2add69f7f750a3d34a276cee06098a0820cbe6f387b2c8e7254",
});
const REVIEW_CLAIM_BINDINGS: Readonly<RuntimeBindings> = Object.freeze({
  profile_key: "gridcrew.m3.synthetic.runtime-bindings.review-claims.v2",
  checksum: "cea394bff04f3a5d63dd09184ccdcb64f6dc845d8f1268560226f5fda4b3a4ab",
});

export function approvalDocumentBindings(version: 1 | 2 = 2): RuntimeBindings {
  return { ...(version === 1 ? APPROVAL_DOCUMENT_BINDINGS : REVIEW_CLAIM_BINDINGS) };
}

export function isApprovalDocumentBindings(value: unknown): value is RuntimeBindings {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const binding = value as Record<string, unknown>;
  return (
    Object.keys(binding).length === 2 &&
    Object.hasOwn(binding, "profile_key") &&
    Object.hasOwn(binding, "checksum") &&
    [APPROVAL_DOCUMENT_BINDINGS, REVIEW_CLAIM_BINDINGS].some(
      (known) => binding.profile_key === known.profile_key && binding.checksum === known.checksum,
    )
  );
}

export function sameEvaluationRuntimeBindings(expected: unknown, actual: unknown): boolean {
  return expected == null
    ? actual == null
    : isApprovalDocumentBindings(expected) &&
        isApprovalDocumentBindings(actual) &&
        expected.profile_key === actual.profile_key &&
        expected.checksum === actual.checksum;
}
