import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

const snapshot = {
  generated_at: "2026-12-10T10:00:00+00:00",
  self_evolution: {
    status: "idle",
    current: null,
    last: {
      when: "2026-12-10T09:58:00+00:00",
      outcome: "已完成",
      summary: "检查了最近的失败任务，留下了一条改进记录。",
    },
    records: [
      {
        when: "2026-12-10T09:58:00+00:00",
        outcome: "已完成",
        summary: "检查了最近的失败任务，留下了一条改进记录。",
      },
      {
        when: "2026-12-10T08:00:00+00:00",
        outcome: "未完成",
        summary: "这次自进化没有完成，系统保留了失败记录。",
      },
    ],
    instructions: [
      { when: "2026-12-10T09:50:00+00:00", text: "改进气泡呈现", status: "已完成" },
    ],
  },
};

const evolutionAction = vi.fn(async () => ({ ok: true, submitted: true }));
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
  it("renders readable status, records and user instructions", async () => {
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf" />);
    await waitFor(() => expect(screen.getByText("当前空闲")).toBeInTheDocument());
    expect(screen.getAllByText(/检查了最近的失败任务/).length).toBeGreaterThan(0);
    expect(screen.getByText(/这次自进化没有完成/)).toBeInTheDocument();
    expect(screen.getByText("改进气泡呈现")).toBeInTheDocument();
    expect(screen.queryByText(/cycle/i)).toBeNull();
    expect(screen.queryByText(/candidate/)).toBeNull();
  });

  it("starts evolution and submits a natural-language instruction", async () => {
    const user = userEvent.setup();
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf-123" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "开始自进化" })).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "开始自进化" }));
    expect(evolutionAction).toHaveBeenCalledWith("run_now", {}, "csrf-123");
    await user.type(screen.getByLabelText("给自进化的要求"), "把气泡改得更好读");
    await user.click(screen.getByRole("button", { name: "提交" }));
    expect(evolutionAction).toHaveBeenCalledWith(
      "instruct", { text: "把气泡改得更好读" }, "csrf-123");
  });
});
