import type { components, CurrentPrincipal } from "@gridcrew/contracts";
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Alert, Button, Card, Select, Space, Typography } from "antd";
import { useEffect, useState } from "react";

import { listUsersPage, request } from "./api";

type Schemas = components["schemas"];
type Assignment = Schemas["TaskAgentHumanAssignment"];
type Checked = Schemas["CheckedEvaluationHumanAssignment"];

export function EvaluationApprovalAssignment({
  principal,
  candidate,
  actions,
  disabled = false,
  onCheckedChange,
}: {
  principal: CurrentPrincipal;
  candidate: Schemas["AssemblyCandidateView"];
  actions: string[];
  disabled?: boolean;
  onCheckedChange?: (value: Checked | undefined) => void;
}) {
  const [primary, setPrimary] = useState<string>();
  const [escalation, setEscalation] = useState<string>();
  const readable =
    candidate.snapshot.scope.tenant_id === principal.selected_tenant_id &&
    ["evaluation:run", "task:create", "identity:read"].every((action) => actions.includes(action));
  const people = useInfiniteQuery({
    queryKey: [
      "evaluation-approval-humans",
      principal.selected_tenant_id,
      principal.principal_id,
      candidate.release_id,
      candidate.checksum,
    ],
    queryFn: ({ pageParam }) => listUsersPage(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    enabled: readable,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const visible = readable && !people.isError && !people.isFetching;
  const excluded = new Set([
    principal.principal_id,
    candidate.evaluation_principal_id,
    candidate.snapshot.employee.principal_id,
  ]);
  const users = visible
    ? [
        ...new Map(
          (people.data?.pages ?? [])
            .flatMap((page) => page.items)
            .filter(
              (person) =>
                person.actor_type === "human" &&
                person.status === "active" &&
                person.membership_status === "active" &&
                !excluded.has(person.id),
            )
            .map((person) => [person.id, person]),
        ).values(),
      ]
    : [];
  const selected =
    users.some((person) => person.id === primary) &&
    (!escalation || (primary !== escalation && users.some((person) => person.id === escalation)));
  const check = useMutation({
    mutationFn: async (assignment: Assignment) => {
      const value = await request<Checked>(
        `/api/v1/employee-releases/${candidate.release_id}/approval-assignments/check`,
        {
          method: "POST",
          cache: "no-store",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": principal.csrf_token },
          body: JSON.stringify({
            candidate_checksum: candidate.checksum,
            human_approval: assignment,
          }),
        },
      );
      if (
        value.tenant_id !== principal.selected_tenant_id ||
        value.release_id !== candidate.release_id ||
        value.candidate_checksum !== candidate.checksum ||
        value.workspace_id !== candidate.evaluation_workspace_id ||
        value.evaluation_context_id !== candidate.evaluation_context_id ||
        value.execution_principal_id !== candidate.evaluation_principal_id ||
        value.human_approval.approver_principal_id !== assignment.approver_principal_id ||
        value.human_approval.escalation_principal_id !== assignment.escalation_principal_id ||
        value.status !== "eligible_at_check"
      )
        throw new Error("人员检查回执与当前候选或指派不一致，请重新检查");
      return value;
    },
  });
  const current =
    selected &&
    visible &&
    !check.isError &&
    check.data?.tenant_id === principal.selected_tenant_id &&
    check.data.release_id === candidate.release_id &&
    check.data.candidate_checksum === candidate.checksum &&
    check.data.human_approval.approver_principal_id === primary &&
    check.data.human_approval.escalation_principal_id === escalation
      ? check.data
      : undefined;
  useEffect(() => {
    onCheckedChange?.(readable ? current : undefined);
  }, [onCheckedChange, readable, current]);
  if (!readable) return null;
  return (
    <Card title="评测任务的人工指派" size="small">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          选择独立的主审批人和可选的升级接手人。此处检查人员及当前范围权限；实际指派随评测运行创建保存，不代表批准任何方案。
        </Typography.Paragraph>
        {people.isError ? <Alert type="error" title="人员列表当前不可读" /> : null}
        <Button
          disabled={disabled}
          loading={people.isFetching}
          onClick={() => {
            check.reset();
            void people.refetch();
          }}
        >
          刷新人员
        </Button>
        {visible ? (
          <>
            <Select
              aria-label="主审批人"
              placeholder="选择主审批人"
              value={primary}
              loading={people.isFetching}
              disabled={disabled || check.isPending}
              options={users.map((person) => ({ value: person.id, label: person.display_name }))}
              onChange={(value) => {
                check.reset();
                setPrimary(value);
                if (escalation === value) setEscalation(undefined);
              }}
            />
            <Select
              aria-label="升级接手人"
              placeholder="升级接手人（可选）"
              allowClear
              value={escalation}
              disabled={disabled || check.isPending}
              options={users
                .filter((person) => person.id !== primary)
                .map((person) => ({ value: person.id, label: person.display_name }))}
              onChange={(value) => {
                check.reset();
                setEscalation(value);
              }}
            />
          </>
        ) : null}
        {people.hasNextPage ? (
          <Button
            disabled={disabled}
            loading={people.isFetchingNextPage}
            onClick={() => void people.fetchNextPage()}
          >
            加载更多人员
          </Button>
        ) : null}
        <Button
          loading={check.isPending}
          disabled={disabled || !selected || !visible}
          onClick={() => {
            if (primary)
              check.mutate({
                approver_principal_id: primary,
                ...(escalation ? { escalation_principal_id: escalation } : {}),
              });
          }}
        >
          检查人工指派
        </Button>
        {check.isError ? (
          <Alert type="error" title="人工指派检查未通过" description={check.error.message} />
        ) : null}
        {current ? (
          <Alert
            type="info"
            title="人工指派范围检查通过"
            description={`检查时间：${current.checked_at}。创建运行及处理具体审批时仍会重新核对权限。`}
          />
        ) : null}
      </Space>
    </Card>
  );
}
