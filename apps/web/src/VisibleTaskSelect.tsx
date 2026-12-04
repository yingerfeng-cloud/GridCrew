import type { CurrentPrincipal } from "@gridcrew/contracts";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Alert, Button, Select, Typography } from "antd";
import { useState } from "react";
import { listTaskPage } from "./api";

export function VisibleTaskSelect({
  principal,
  label,
  value,
  onChange,
}: {
  principal: CurrentPrincipal;
  label: string;
  value: string | undefined;
  onChange: (id: string) => void;
}) {
  const [requested, setRequested] = useState(false);
  const tasks = useInfiniteQuery({
    queryKey: ["tasks", principal.selected_tenant_id, "pages", principal.principal_id],
    queryFn: ({ pageParam }) => listTaskPage(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: !!principal.selected_tenant_id && requested,
  });
  const items = tasks.data?.pages.flatMap((page) => page.items);
  return (
    <>
      <Select
        aria-label={label}
        showSearch={{ optionFilterProp: "label" }}
        placeholder="选择可见任务"
        value={value}
        loading={tasks.isFetching}
        onOpenChange={(open) => {
          if (open) setRequested(true);
        }}
        options={items?.map((task) => ({
          value: task.id,
          label: `${task.business_key} · ${task.goal}`,
        }))}
        onChange={onChange}
      />
      {requested && tasks.isError ? <Alert type="error" title={tasks.error.message} /> : null}
      {requested && tasks.data ? (
        <Typography.Text type="secondary">
          已加载 {items?.length}/{tasks.data.pages[0]?.total} 条可见任务，搜索范围为已加载记录。
        </Typography.Text>
      ) : null}
      {requested && tasks.hasNextPage ? (
        <Button loading={tasks.isFetchingNextPage} onClick={() => void tasks.fetchNextPage()}>
          加载更多可见任务
        </Button>
      ) : null}
    </>
  );
}
