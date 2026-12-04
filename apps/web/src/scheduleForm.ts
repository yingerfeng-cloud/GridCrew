import type { ArtifactVersionList, CreateScheduleRequest, ScheduleView } from "@gridcrew/contracts";

export function requireLegacyScheduleRevisionTemplate(
  template: ScheduleView["current_revision"]["task_template"],
): CreateScheduleRequest["task_template"] {
  if ("task" in template) {
    throw new Error("此计划需要显式修订员工版本和输入，不能只修改目标");
  }
  return template;
}

export type ScheduleDraft = {
  businessKey: string;
  workspaceId?: string;
  releaseId?: string;
  servicePrincipalId?: string;
  artifactId?: string;
  artifactVersion?: ArtifactVersionList["items"][number];
  goal: string;
  timingKind: "daily" | "interval";
  hour: number;
  minute: number;
  everySeconds: number;
  timeZone: string;
  overlap: "skip" | "buffer_one";
  catchupSeconds: number;
  backfillLimit: number;
  reason: string;
};

export function buildCreateScheduleRequest(draft: ScheduleDraft): CreateScheduleRequest {
  if (
    !draft.workspaceId ||
    !draft.releaseId ||
    !draft.servicePrincipalId ||
    !draft.artifactId ||
    !draft.artifactVersion ||
    draft.artifactVersion.storage_status !== "available" ||
    draft.artifactVersion.scan_status !== "clean"
  ) {
    throw new Error("请选择空间、员工版本、服务身份及已验证的成果版本");
  }
  if (!draft.businessKey.trim() || !draft.goal.trim() || !draft.reason.trim()) {
    throw new Error("请填写计划标识、任务目标和操作原因");
  }
  return {
    business_key: draft.businessKey.trim(),
    workspace_id: draft.workspaceId,
    employee_release_id: draft.releaseId,
    service_principal_id: draft.servicePrincipalId,
    spec: {
      schema_version: 1,
      timing:
        draft.timingKind === "daily"
          ? { kind: "daily", hour: draft.hour, minute: draft.minute }
          : { kind: "interval", every_seconds: draft.everySeconds },
      time_zone: draft.timeZone.trim(),
      overlap_policy: draft.overlap,
      catchup_window_seconds: draft.catchupSeconds,
      max_backfill_occurrences: draft.backfillLimit,
    },
    task_template: {
      schema_version: 1,
      goal: draft.goal.trim(),
      risk_level: "low",
      artifact_id: draft.artifactId,
      artifact_version: draft.artifactVersion.version,
      expected_checksum: draft.artifactVersion.checksum,
      require_approval: false,
    },
    reason: draft.reason.trim(),
  };
}
