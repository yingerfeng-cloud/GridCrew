import type { CurrentPrincipal } from "@gridcrew/contracts";
import { Alert, Button, Card, Space, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import {
  readEmployeePublication,
  requestEmployeePublication,
  type PublicationOperation,
  type PublicationSelection,
  type PublicationView,
} from "./employeePublicationApi";

type Props = { selection: PublicationSelection; principal: CurrentPrincipal; actions: string[] };
const reasonText = {
  evaluation_not_passed: "所选评测尚未全部达标",
  evaluation_sources_changed: "评测来源或核验条件已变化",
  shared_funding_not_passed: "共享模型费用账目仍需核对",
  comparison_required: "已有正式版本，需要选择其评测结果进行回归对比",
  comparison_not_clear: "版本对比存在回归、未知项或来源变化",
};
const states = {
  not_started: "等待启动发布核验",
  running: "正在核验发布条件",
  completed: "发布核验已结束",
  failed: "发布流程失败，请查看回执并重新核对",
  canceled: "发布流程已取消",
  terminated: "发布流程已终止",
  timed_out: "发布流程已超时",
  unavailable: "执行状态暂时无法确认，请稍后刷新",
};

function PublicationBody({ selection, principal }: Props) {
  const [operation, setOperation] = useState<PublicationOperation>();
  const [view, setView] = useState<PublicationView>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();
  const requestKey = useRef(crypto.randomUUID());
  const controller = useRef<AbortController | null>(null);
  const epoch = useRef(0);
  useEffect(() => {
    const clear = () => {
      epoch.current += 1;
      controller.current?.abort();
      setView(undefined);
      setError(undefined);
      setPending(false);
    };
    window.addEventListener("focus", clear);
    return () => {
      epoch.current += 1;
      controller.current?.abort();
      window.removeEventListener("focus", clear);
    };
  }, []);
  const read = async () => {
    if (!operation) return;
    const version = ++epoch.current;
    controller.current?.abort();
    controller.current = new AbortController();
    setPending(true);
    setError(undefined);
    setView(undefined);
    try {
      const result = await readEmployeePublication(
        operation,
        selection,
        principal,
        controller.current.signal,
      );
      if (version === epoch.current) setView(result);
    } catch (e) {
      if (version === epoch.current) setError(e instanceof Error ? e.message : "发布状态读取失败");
    } finally {
      if (version === epoch.current) setPending(false);
    }
  };
  const submit = async () => {
    const version = ++epoch.current;
    controller.current?.abort();
    controller.current = new AbortController();
    if (
      view &&
      ((view.receipt && view.receipt.decision !== "passed") ||
        (!view.receipt &&
          ["failed", "canceled", "terminated", "timed_out"].includes(view.native_status)))
    ) {
      requestKey.current = crypto.randomUUID();
      setOperation(undefined);
    }
    setPending(true);
    setError(undefined);
    setView(undefined);
    try {
      const result = await requestEmployeePublication(
        selection,
        principal,
        requestKey.current,
        controller.current.signal,
      );
      if (version === epoch.current) setOperation(result);
    } catch (e) {
      if (version === epoch.current) setError(e instanceof Error ? e.message : "发布请求提交失败");
    } finally {
      if (version === epoch.current) setPending(false);
    }
  };
  const r = view?.receipt;
  const closedWithoutReceipt =
    !!view && !r && ["failed", "canceled", "terminated", "timed_out"].includes(view.native_status);
  return (
    <Card title="发布版本">
      <Space orientation="vertical" className="form-stack">
        <Typography.Paragraph>
          所选结果尚需由服务端核对当前完整评测、权限、来源、版本回归和费用账目。提交后可刷新查看核验进展；发布完成后，还需激活到目标业务空间。
        </Typography.Paragraph>
        <Space>
          <Button
            type="primary"
            loading={pending}
            disabled={
              pending || (!!operation && !r && !closedWithoutReceipt) || r?.decision === "passed"
            }
            onClick={() => void submit()}
          >
            {(r && r.decision !== "passed") || closedWithoutReceipt
              ? "重新提交发布核验"
              : "提交发布核验"}
          </Button>
          {operation ? (
            <Button disabled={pending} onClick={() => void read()}>
              刷新发布回执
            </Button>
          ) : null}
        </Space>
        {error ? (
          <Alert type="error" title="发布请求或回执当前不可确认" description={error} />
        ) : null}
        {operation && !view && !error ? (
          <Alert
            type="info"
            title="请求已登记，等待核对发布回执"
            description="请求被接受后仍需完成发布核验，请刷新查看结果。"
          />
        ) : null}
        {view ? <Alert type="info" title={states[view.native_status]} /> : null}
        {r ? (
          <Alert
            type={
              r.decision === "passed" ? "success" : r.decision === "failed" ? "error" : "warning"
            }
            title={r.decision === "passed" ? "员工版本已发布" : "尚未满足发布条件"}
            description={
              r.decision === "passed"
                ? "发布事实已保存。空间激活完成后方可用于该空间的新任务。"
                : r.reasons.map((v) => reasonText[v]).join("；")
            }
          />
        ) : null}
      </Space>
    </Card>
  );
}

export function EmployeePublication(props: Props) {
  const { selection, principal, actions } = props;
  if (
    selection.candidate.snapshot.scope.tenant_id !== principal.selected_tenant_id ||
    ![
      "employee_release:publish",
      "employee_release:read",
      "employee_assembly:read",
      "evaluation:read",
      "task:read",
      "execution:read",
      "evidence:read",
    ].every((v) => actions.includes(v))
  )
    return null;
  return (
    <PublicationBody
      key={[
        principal.principal_id,
        principal.selected_tenant_id,
        actions.slice().sort().join("|"),
        selection.candidate.release_id,
        selection.candidate.checksum,
        selection.result.run.run_id,
        selection.result.resultId,
        selection.baseline?.run.run_id,
        selection.baseline?.resultId,
      ].join(":")}
      {...props}
    />
  );
}
