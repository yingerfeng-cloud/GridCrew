import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useMutation } from "@tanstack/react-query";
import { Alert, Button, Card, List, Space, Typography } from "antd";
import { useEffect, useRef } from "react";

import type { EvaluationCandidate } from "./evaluationRunApi";
import { readPublicationFunding } from "./publicationFundingApi";

type Props = { candidate: EvaluationCandidate; principal: CurrentPrincipal; actions: string[] };
const reasons = {
  funding_not_enrolled: "尚无已授权的共享预算登记",
  funding_accounts_missing: "预算来源账户尚未齐备",
  funding_unused: "尚无可核验的调用账目",
  funding_counter_mismatch: "账户汇总与原始账目不一致",
  funding_invalid_graph: "调用的预算关联或结算来源不完整",
  funding_limit_exceeds_authorization: "账户上限超出已授权额度",
  funding_ceiling_exceeded: "已确认或仍占用的额度超过预算",
  funding_reservations_unresolved: "仍有预留或待对账调用",
};

function FundingBody({ candidate }: Props) {
  const controller = useRef<AbortController | null>(null);
  const read = useMutation({
    mutationFn: () => {
      controller.current?.abort();
      controller.current = new AbortController();
      return readPublicationFunding(candidate, controller.current.signal);
    },
    gcTime: 0,
    retry: false,
  });
  const reset = read.reset;
  useEffect(() => {
    const clear = () => {
      controller.current?.abort();
      reset();
    };
    window.addEventListener("focus", clear);
    return () => {
      controller.current?.abort();
      window.removeEventListener("focus", clear);
    };
  }, [reset]);
  const value =
    !read.isError && !read.isPending && read.data?.candidate_checksum === candidate.checksum
      ? read.data
      : undefined;
  const titles = {
    passed: "共享模型预算条件已核对",
    failed: "共享模型预算核验未通过",
    unknown: "共享模型预算仍有待核验项",
  };
  return (
    <Card title="发布前的共享模型预算核验">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          核对共享总额、每日账目和待结算调用。此处只展示当前预算观察，正式发布仍需完整评测与发布流程。
        </Typography.Paragraph>
        <Button loading={read.isPending} onClick={() => read.mutate()}>
          核对发布预算条件
        </Button>
        {read.isPending ? <Alert type="info" title="正在核对当前权限与共享预算账目" /> : null}
        {read.isError ? (
          <Alert type="error" title="发布预算条件当前不可读" description={read.error.message} />
        ) : null}
        {value ? (
          <>
            <Alert
              type={
                value.status === "failed"
                  ? "error"
                  : value.status === "unknown"
                    ? "warning"
                    : "info"
              }
              title={titles[value.status]}
              description="本次核验未签发发布资格。"
            />
            <Typography.Text>核验时间：{value.observed_at}</Typography.Text>
            {value.verification_basis === "bounded_test_ledger" ? (
              <Typography.Paragraph>
                {value.retained_reservations === "present"
                  ? "已保留待核对预算，账单费用仍需另行确认。"
                  : value.retained_reservations === "absent"
                    ? "按测试用量核算及预算占用核验，账单费用单独记录。"
                    : "共享预算来源尚未齐备。"}
              </Typography.Paragraph>
            ) : null}
            {value.reasons.length ? (
              <List
                size="small"
                dataSource={value.reasons}
                renderItem={(v) => <List.Item>{reasons[v]}</List.Item>}
              />
            ) : null}
          </>
        ) : null}
      </Space>
    </Card>
  );
}

export function PublicationFundingCheck(props: Props) {
  const { candidate, principal, actions } = props;
  if (
    candidate.snapshot.scope.tenant_id !== principal.selected_tenant_id ||
    !["employee_release:publish", "employee_release:read", "employee_assembly:read"].every((v) =>
      actions.includes(v),
    )
  )
    return null;
  return (
    <FundingBody
      key={[
        principal.selected_tenant_id,
        principal.principal_id,
        actions.slice().sort().join("|"),
        candidate.release_id,
        candidate.checksum,
      ].join(":")}
      {...props}
    />
  );
}
