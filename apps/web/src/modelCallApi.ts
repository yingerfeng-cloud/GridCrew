import type { components } from "@gridcrew/contracts";

import { request } from "./api";

export type ModelCallPage = components["schemas"]["TaskModelCallList"];
export type ModelReceiptPage = components["schemas"]["TaskModelReceiptList"];

export async function listTaskModelCalls(
  tenantId: string,
  taskId: string,
  cursor?: string,
): Promise<ModelCallPage> {
  const query = new URLSearchParams({ limit: "20" });
  if (cursor) query.set("cursor", cursor);
  const page = await request<ModelCallPage>(
    `/api/v1/tasks/${encodeURIComponent(taskId)}/model-calls?${query}`,
  );
  if (
    page.tenant_id !== tenantId ||
    page.task_id !== taskId ||
    page.items.some((item) => item.task_id !== taskId)
  ) {
    throw new Error("模型调用记录与当前任务不一致");
  }
  return page;
}

export async function listTaskModelReceipts(
  tenantId: string,
  taskId: string,
  callId: string,
  cursor?: string,
): Promise<ModelReceiptPage> {
  const query = new URLSearchParams({ limit: "20" });
  if (cursor) query.set("cursor", cursor);
  const page = await request<ModelReceiptPage>(
    `/api/v1/tasks/${encodeURIComponent(taskId)}/model-calls/${encodeURIComponent(callId)}/receipts?${query}`,
  );
  if (
    page.tenant_id !== tenantId ||
    page.task_id !== taskId ||
    page.call_id !== callId ||
    page.items.some((item) => item.call_id !== callId)
  ) {
    throw new Error("模型回执与当前调用不一致");
  }
  return page;
}
