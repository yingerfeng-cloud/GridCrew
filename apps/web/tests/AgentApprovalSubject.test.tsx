// Recorded-plan DTO from the production reader over explicit SQL/IAM/registry doubles.
import type { TaskAgentApprovalReview } from "@gridcrew/contracts";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AgentApprovalSubject } from "../src/AgentApprovalSubject";
import recorded from "./fixtures/agent-approval-review.json";

const review = recorded as TaskAgentApprovalReview;
const step = review.subject.steps[0];
const source = review.sources[0];
const parameter = review.parameters[0];
if (!step || !source || !parameter) throw new Error("Synthetic review fixture is incomplete");
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onReview = vi.fn();
  const props = {
    tenantId: review.subject.scope.tenant_id,
    principalId: "human",
    approvalId: review.approval_id,
    taskId: review.task_id,
    round: review.round,
    subjectDigest: review.subject_digest,
    onReview,
  };
  render(
    <QueryClientProvider client={client}>
      <AgentApprovalSubject {...props} />
    </QueryClientProvider>,
  );
  return { client, onReview };
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("reads only on request, escapes recorded parameters, and binds the verified digest", async () => {
  const fetch = vi.fn().mockResolvedValue(json(review));
  vi.stubGlobal("fetch", fetch);
  const { onReview } = mount();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
  await screen.findByText(source.title, { exact: false });
  expect(screen.getByLabelText(`已登记参数 ${step.step_key}`).textContent).toBe(
    JSON.stringify(JSON.parse(parameter.parameters_json), null, 2),
  );
  await waitFor(() =>
    expect(onReview).toHaveBeenLastCalledWith(expect.any(String), review.subject_digest),
  );
  expect(fetch.mock.calls[0]?.[0]).toContain(
    `/approvals/${review.approval_id}/rounds/${review.round}/agent-subject`,
  );
  expect((fetch.mock.calls[0]?.[1] as RequestInit)?.cache).toBe("no-store");
});

it("hides cached parameters immediately during revalidation and after revoked access", async () => {
  let denied = false;
  let release: (response: Response) => void = () => undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn(() =>
      denied
        ? new Promise<Response>((resolve) => {
            release = resolve;
          })
        : Promise.resolve(json(review)),
    ),
  );
  const { onReview } = mount();
  fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
  await screen.findByLabelText(`已登记参数 ${step.step_key}`);
  denied = true;
  fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
  await waitFor(() =>
    expect(screen.queryByLabelText(`已登记参数 ${step.step_key}`)).not.toBeInTheDocument(),
  );
  await waitFor(() => expect(onReview).toHaveBeenLastCalledWith(expect.any(String), undefined));
  release(json({ error: { code: "denied", message: "Synthetic permission revoked" } }, 403));
  await screen.findByText("审批资料当前不可读，请检查权限或刷新重试");
  expect(screen.queryByText(source.title, { exact: false })).not.toBeInTheDocument();
});

it.each(["subject", "tenant", "round"])("refuses a response from another %s", async (change) => {
  const value = structuredClone(review);
  if (change === "subject") value.subject_digest = "f".repeat(64);
  if (change === "tenant") value.subject.scope.tenant_id = "other-tenant";
  if (change === "round") value.round += 1;
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(value)));
  const { onReview } = mount();
  fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
  await screen.findByText("审批资料当前不可读，请检查权限或刷新重试");
  expect(screen.queryByLabelText(`已登记参数 ${step.step_key}`)).not.toBeInTheDocument();
  expect(onReview.mock.calls.every(([, digest]) => digest === undefined)).toBe(true);
});

it.each(["input", "risk", "disabled"])(
  "keeps historical data readable but approval disabled for changed %s",
  async (change) => {
    const value = structuredClone(review);
    if (change === "input") value.input_status = "superseded";
    if (change === "risk") value.current_task_risk_level = "critical";
    if (change === "disabled")
      value.capabilities.forEach((item) => {
        item.status = "disabled";
      });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(value)));
    const { onReview } = mount();
    fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
    await screen.findByText("输入、风险或能力状态已变化，请刷新任务后审批");
    expect(screen.getByLabelText(`已登记参数 ${step.step_key}`)).toBeInTheDocument();
    expect(onReview.mock.calls.every(([, digest]) => digest === undefined)).toBe(true);
  },
);
