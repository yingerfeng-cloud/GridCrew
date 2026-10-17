// Actual UI/API helper; HTTP responses are explicit synthetic software fixtures.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TaskReview } from "../src/TaskReview";
import review from "./fixtures/agent-approval-review.json";

const step = review.subject.steps[0];
if (!step) throw new Error("Synthetic review fixture is incomplete");
const principal = {
  principal_id: "human",
  actor_type: "human",
  display_name: "Synthetic approver",
  selected_tenant_id: review.subject.scope.tenant_id,
  tenants: [],
  csrf_token: "synthetic-csrf",
};
const approval = {
  id: review.approval_id,
  task_id: review.task_id,
  approval_type: "agent_plan",
  rounds: [
    {
      round: review.round,
      subject_digest: review.subject_digest,
      status_view: "pending",
      decision: null,
      deadline_at: "2026-10-18T01:00:00Z",
      approver_principal_id: principal.principal_id,
    },
  ],
};
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status });
function mount() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TaskReview principal={principal} />
    </QueryClientProvider>,
  );
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("requires a current plan review and retries the original command and digest after a lost response", async () => {
  const submissions: Record<string, unknown>[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => {
      if (url.endsWith("/decisions")) {
        submissions.push(JSON.parse(init?.body as string) as Record<string, unknown>);
        return submissions.length === 1
          ? Promise.reject(new Error("Synthetic response lost"))
          : Promise.resolve(
              json(
                {
                  task_id: review.task_id,
                  command_id: submissions[0]?.command_id,
                  phase: "persisted",
                },
                202,
              ),
            );
      }
      return Promise.resolve(
        json(
          url.includes("agent-subject")
            ? review
            : url.includes("/commands/")
              ? { phase: "completed", result_code: "synthetic.only" }
              : url.endsWith("/approvals")
                ? { items: [approval] }
                : { items: [] },
        ),
      );
    }),
  );
  mount();
  fireEvent.change(await screen.findByLabelText("审批原因"), {
    target: { value: "Synthetic review accepted" },
  });
  expect(screen.getByRole("button", { name: "提交审批命令" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /查看已登记方案/ }));
  await waitFor(() => expect(screen.getByRole("button", { name: "提交审批命令" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "提交审批命令" }));
  fireEvent.click(await screen.findByRole("button", { name: "用原命令 ID 重试审批" }));
  await waitFor(() => expect(submissions).toHaveLength(2));
  expect(submissions[0]).toEqual(submissions[1]);
  expect(submissions[0]?.expected_subject_digest).toBe(review.subject_digest);
});

it("removes an open private subject when inbox access is revoked", async () => {
  let denied = false;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      Promise.resolve(
        denied && url.endsWith("/approvals")
          ? json({ error: { code: "denied", message: "Synthetic inbox revoked" } }, 403)
          : json(
              url.includes("agent-subject")
                ? review
                : { items: url.endsWith("/approvals") ? [approval] : [] },
            ),
      ),
    ),
  );
  mount();
  fireEvent.click(await screen.findByRole("button", { name: /查看已登记方案/ }));
  await screen.findByLabelText(`已登记参数 ${step.step_key}`);
  denied = true;
  fireEvent.click(screen.getByRole("button", { name: /刷\s*新/ }));
  await screen.findByText("Synthetic inbox revoked");
  expect(screen.queryByLabelText(`已登记参数 ${step.step_key}`)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "提交审批命令" })).not.toBeInTheDocument();
});
