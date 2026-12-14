import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

const snapshot = {
  generated_at: "2026-12-10T10:00:00+00:00",
  self_evolution: {
    status: "idle",
    current: null,
    last: null,
    records: [],
    instructions: [],
    queue: { running: null, pending: [], active_job: "" },
    history: [
      {
        when: "2026-12-10T09:58:00+00:00",
        source: "user",
        source_label: "我提的要求",
        request: "把气泡轨迹放到正文前",
        outcome: "已完成",
        summary: "已隔离验证并落地。",
        production_effective: true,
      },
      {
        when: "2026-12-10T08:00:00+00:00",
        source: "auto",
        source_label: "系统自动检测",
        request: "系统自动检测到的改进",
        outcome: "未完成",
        summary: "候选未通过隔离验证。",
        production_effective: false,
      },
    ],
  },
};

const evolutionAction = vi.fn(async () => ({ ok: true, queued: true, started: true, position: 0 }));
const evolution = vi.fn(async () => snapshot);

vi.mock("../lib/api", () => ({
  api: {
    evolution: () => evolution(),
    evolutionAction: (...args: unknown[]) => evolutionAction(...args),
    evolutionEvents: vi.fn(async () => ({ events: [] })),
  },
}));

import { EvolutionPanel } from "../components/EvolutionPanel";

describe("EvolutionPanel", () => {
  it("renders one merged history with source and result", async () => {
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf" />);
    await waitFor(() => expect(screen.getByText("历史记录")).toBeInTheDocument());
    expect(screen.getByText("把气泡轨迹放到正文前")).toBeInTheDocument();
    expect(screen.getByText("系统自动检测到的改进")).toBeInTheDocument();
    expect(screen.getByText("我提的要求")).toBeInTheDocument();
    expect(screen.getByText("系统自动检测")).toBeInTheDocument();
    expect(screen.getByText("已落地")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "开始自进化" })).toBeNull();
  });

  it("sends a request from the input without a start button", async () => {
    const user = userEvent.setup();
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf-123" />);
    await waitFor(() => expect(screen.getByLabelText("给自进化的要求")).toBeInTheDocument());
    await user.type(screen.getByLabelText("给自进化的要求"), "把表格做成独立 block");
    await user.click(screen.getByRole("button", { name: "发送" }));
    expect(evolutionAction).toHaveBeenCalledWith(
      "instruct", { text: "把表格做成独立 block" }, "csrf-123");
  });
});
