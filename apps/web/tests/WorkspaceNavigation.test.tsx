// Router and DOM software checks; no API, identity, or persisted business writes.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useEffect, useState, type FormEvent } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, expect, it, vi } from "vitest";

import { WorkspaceNavigation, type WorkspaceNavigationItem } from "../src/WorkspaceNavigation";

afterEach(cleanup);

function LocationProbe() {
  const location = useLocation();
  return <output aria-label="当前查询参数">{location.search}</output>;
}

function mount(items: WorkspaceNavigationItem[], entry = "/workspace") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <WorkspaceNavigation items={items} />
      <LocationProbe />
    </MemoryRouter>,
  );
}

it("opens the URL-selected area without mounting any unvisited areas", () => {
  const mounted = vi.fn();
  function Area({ name }: { name: string }) {
    useEffect(() => {
      mounted(name);
    }, [name]);
    return <div>{name}内容</div>;
  }
  mount(
    [
      {
        key: "employees",
        label: "员工装配",
        description: "配置真实员工",
        children: <Area name="员工" />,
      },
      {
        key: "tasks",
        label: "任务运行",
        description: "查询现有任务进展",
        children: <Area name="任务" />,
      },
      {
        key: "diagnostics",
        label: "运行诊断",
        description: "查看当前运行状态",
        children: <Area name="诊断" />,
      },
    ],
    "/workspace?tenant=selected&view=tasks&filter=pending",
  );

  expect(screen.getByRole("navigation", { name: "工作区导航" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "任务运行" })).toBeInTheDocument();
  expect(screen.getByText("查询现有任务进展")).toBeInTheDocument();
  expect(screen.getByText("任务内容")).toBeInTheDocument();
  expect(screen.queryByText("员工内容")).not.toBeInTheDocument();
  expect(screen.queryByText("诊断内容")).not.toBeInTheDocument();
  expect(mounted.mock.calls).toEqual([["任务"]]);
  expect(screen.getByRole("link", { name: "任务运行" })).toHaveAttribute("aria-current", "page");
  const link = screen.getByRole("link", { name: "员工装配" });
  expect(link).toHaveAttribute("href", "/workspace?tenant=selected&view=employees&filter=pending");
});

it("preserves unsaved inputs while hiding inactive areas and never submits when navigating", () => {
  const submit = vi.fn((event: FormEvent<HTMLFormElement>) => event.preventDefault());
  function Draft() {
    const [value, setValue] = useState("");
    return (
      <form onSubmit={submit}>
        <label htmlFor="workspace-draft">未保存职责</label>
        <input
          id="workspace-draft"
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
        <button type="submit">保存职责</button>
      </form>
    );
  }
  mount(
    [
      { key: "employees", label: "员工装配", description: "配置真实员工", children: <Draft /> },
      {
        key: "tasks",
        label: "任务运行",
        description: "查询现有任务进展",
        children: <button type="button">刷新任务</button>,
      },
    ],
    "/workspace?tenant=selected&filter=pending",
  );
  const input = screen.getByRole("textbox", { name: "未保存职责" });
  fireEvent.change(input, { target: { value: "尚未保存的职责修改" } });
  fireEvent.click(screen.getByRole("link", { name: "任务运行" }));

  expect(screen.getByRole("heading", { level: 1, name: "任务运行" })).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "未保存职责" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "保存职责" })).not.toBeInTheDocument();
  expect(input.closest("section")).toHaveAttribute("hidden");
  expect(input.closest("section")).toHaveAttribute("inert");
  expect(input.closest("section")).toHaveAttribute("aria-hidden", "true");
  const query = new URLSearchParams(screen.getByLabelText("当前查询参数").textContent ?? "");
  expect(query.get("tenant")).toBe("selected");
  expect(query.get("filter")).toBe("pending");
  expect(query.get("view")).toBe("tasks");

  fireEvent.click(screen.getByRole("link", { name: "员工装配" }));
  expect(screen.getByRole("textbox", { name: "未保存职责" })).toBe(input);
  expect(input).toHaveValue("尚未保存的职责修改");
  expect(screen.queryByRole("button", { name: "刷新任务" })).not.toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
});

it("falls back to the first area for missing or invalid view parameters", () => {
  const items = [
    {
      key: "employees",
      label: "员工装配",
      description: "配置真实员工",
      children: <div>默认员工区域</div>,
    },
    {
      key: "tasks",
      label: "任务运行",
      description: "查询现有任务进展",
      children: <div>其他任务区域</div>,
    },
  ];
  for (const search of ["", "?view=unknown"]) {
    const { unmount } = mount(items, `/workspace${search}`);
    expect(screen.getByRole("heading", { level: 1, name: "员工装配" })).toBeInTheDocument();
    expect(screen.getByText("默认员工区域")).toBeInTheDocument();
    expect(screen.queryByText("其他任务区域")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "员工装配" })).toHaveAttribute("aria-current", "page");
    unmount();
  }
});
