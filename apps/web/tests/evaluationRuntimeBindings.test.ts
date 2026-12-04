import { describe, expect, it } from "vitest";

import {
  approvalDocumentBindings,
  isApprovalDocumentBindings,
  sameEvaluationRuntimeBindings,
} from "../src/evaluationRuntimeBindings";

describe("fixed evaluation source profiles", () => {
  it("uses the claim-complete profile for a new request and retains the old profile", () => {
    expect(approvalDocumentBindings().profile_key).toBe(
      "gridcrew.m3.synthetic.runtime-bindings.review-claims.v2",
    );
    expect(isApprovalDocumentBindings(approvalDocumentBindings())).toBe(true);
    expect(isApprovalDocumentBindings(approvalDocumentBindings(1))).toBe(true);
  });

  it("never matches a saved request to a different profile", () => {
    expect(
      sameEvaluationRuntimeBindings(approvalDocumentBindings(), approvalDocumentBindings()),
    ).toBe(true);
    expect(
      sameEvaluationRuntimeBindings(approvalDocumentBindings(1), approvalDocumentBindings(1)),
    ).toBe(true);
    expect(
      sameEvaluationRuntimeBindings(approvalDocumentBindings(1), approvalDocumentBindings()),
    ).toBe(false);
    expect(sameEvaluationRuntimeBindings(null, null)).toBe(true);
    expect(sameEvaluationRuntimeBindings(null, approvalDocumentBindings())).toBe(false);
  });

  it("rejects mixed checksums and caller source mappings", () => {
    expect(
      isApprovalDocumentBindings({
        ...approvalDocumentBindings(),
        checksum: approvalDocumentBindings(1).checksum,
      }),
    ).toBe(false);
    expect(isApprovalDocumentBindings({ ...approvalDocumentBindings(), case_sources: {} })).toBe(
      false,
    );
  });
});
