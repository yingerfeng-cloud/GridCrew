import { describe, expect, it } from "vitest";

import {
  buildCreateScheduleRequest,
  requireLegacyScheduleRevisionTemplate,
  type ScheduleDraft,
} from "../src/scheduleForm";

const valid: ScheduleDraft = {
  businessKey: " morning-check ",
  workspaceId: "55000000-0000-4000-8000-000000000001",
  releaseId: "66000000-0000-4000-8000-000000000001",
  servicePrincipalId: "77000000-0000-4000-8000-000000000001",
  artifactId: "88000000-0000-4000-8000-000000000001",
  artifactVersion: {
    artifact_id: "88000000-0000-4000-8000-000000000001",
    version: 2,
    checksum: "a".repeat(64),
    size_bytes: 12,
    media_type: "text/plain",
    storage_status: "available",
    scan_status: "clean",
    created_by: "99000000-0000-4000-8000-000000000001",
  },
  goal: " 核对日报 ",
  timingKind: "daily",
  hour: 9,
  minute: 30,
  everySeconds: 3600,
  timeZone: " Asia/Shanghai ",
  overlap: "skip",
  catchupSeconds: 300,
  backfillLimit: 5,
  reason: " 上线核验 ",
};

describe("Schedule creation form", () => {
  it("keeps legacy revisions and refuses to rewrite a fixed formal task as a legacy goal", () => {
    const legacy = buildCreateScheduleRequest(valid).task_template;
    expect(requireLegacyScheduleRevisionTemplate(legacy)).toBe(legacy);
    expect(() =>
      requireLegacyScheduleRevisionTemplate({
        ...legacy,
        schema_version: 2,
        task: {
          schema_version: 2,
          business_key: "formal-schedule",
          employee_id: "66000000-0000-4000-8000-000000000002",
          workspace_id: valid.workspaceId!,
          employee_release_id: valid.releaseId!,
          activation_revision: 1,
          release_checksum: "b".repeat(64),
          goal: legacy.goal,
          risk_level: "low",
          require_approval: false,
          sources: [],
          goal_input: {
            artifact_id: legacy.artifact_id,
            artifact_version: legacy.artifact_version,
            checksum: legacy.expected_checksum,
          },
          budget_round_key: "schedule-round",
          reason: "合成固定版本修订检查",
        },
      }),
    ).toThrow("显式修订员工版本和输入");
  });
  it("binds the selected immutable input and starts with a bounded daily spec", () => {
    const result = buildCreateScheduleRequest(valid);
    expect(result).toMatchObject({
      business_key: "morning-check",
      spec: {
        timing: { kind: "daily", hour: 9, minute: 30 },
        time_zone: "Asia/Shanghai",
        overlap_policy: "skip",
        catchup_window_seconds: 300,
        max_backfill_occurrences: 5,
      },
      task_template: {
        goal: "核对日报",
        risk_level: "low",
        artifact_version: 2,
        expected_checksum: "a".repeat(64),
        require_approval: false,
      },
      reason: "上线核验",
    });
  });

  it("supports a bounded interval without changing the selected input version", () => {
    const result = buildCreateScheduleRequest({
      ...valid,
      timingKind: "interval",
      everySeconds: 900,
      overlap: "buffer_one",
    });
    expect(result.spec.timing).toEqual({ kind: "interval", every_seconds: 900 });
    expect(result.task_template.artifact_version).toBe(2);
  });

  it("refuses an unverified or missing source before sending a mutation", () => {
    expect(() => buildCreateScheduleRequest({ ...valid, artifactVersion: undefined })).toThrow();
    expect(() =>
      buildCreateScheduleRequest({
        ...valid,
        artifactVersion: { ...valid.artifactVersion!, scan_status: "blocked" },
      }),
    ).toThrow();
  });
});
