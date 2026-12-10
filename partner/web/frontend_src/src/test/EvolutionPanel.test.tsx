import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

const snapshot = {
  generated_at: "2026-12-10T10:00:00+00:00",
  daemon: {
    status: "idle",
    owner_id: "daemon_test",
    cycles_completed: 3,
    cycles_today: 1,
    last_cycle_at: "2026-12-10T09:58:00+00:00",
    budget: { max_cycles_per_day: 24 },
    checkpoint: { phase: "completed", cycle: 3 },
  },
  timeline: [
    { seq: 1, at: "2026-12-10T09:58:00+00:00", event: "cycle_started", cycle: 3 },
    { seq: 2, at: "2026-12-10T09:58:01+00:00", event: "cycle_completed", cycle: 3 },
  ],
  cycles: [],
  candidates: [
    {
      candidate_id: "usage_correction",
      kind: "correction",
      title: "用户纠正：把纠正点变成回归用例/提示约束",
      status: "open",
      score: 42.5,
      evidence_strength: 40,
    },
  ],
  candidate_total: 1,
  applied: [
    {
      candidate_id: "cand_1",
      applied: true,
      production_effective: true,
      rolled_back: false,
      benchmark_ok: true,
    },
  ],
  knowledge: [{ id: "kn_a", title: "知识 A", version: 1 }],
  active_learning: [{ candidate_id: "kn_ext_a", title: "外部候选 A", status: "candidate" }],
  instructions: [],
};

const evolutionAction = vi.fn(async () => ({ ok: true }));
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
  it("renders daemon, candidates, applied changes and knowledge from the API", async () => {
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf" />);
    await waitFor(() => expect(screen.getByText(/累计 cycle/)).toBeInTheDocument());
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText(/用户纠正/)).toBeInTheDocument();
    expect(screen.getByText(/benchmark 通过/)).toBeInTheDocument();
    expect(screen.getByText("知识 A")).toBeInTheDocument();
    expect(screen.getByText(/外部候选 A/)).toBeInTheDocument();
    expect(screen.getByText(/cycle_started/)).toBeInTheDocument();
  });

  it("sends pause and approve actions with CSRF", async () => {
    const user = userEvent.setup();
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf-123" />);
    await waitFor(() => expect(screen.getByText(/用户纠正/)).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "暂停" }));
    expect(evolutionAction).toHaveBeenCalledWith("pause", { reason: "console" }, "csrf-123");
    await user.click(screen.getByRole("button", { name: "审批通过" }));
    expect(evolutionAction).toHaveBeenCalledWith(
      "approve",
      { kind: "backlog", target: "usage_correction" },
      "csrf-123",
    );
  });

  it("sends an instruction and run_now", async () => {
    const user = userEvent.setup();
    render(<EvolutionPanel open onClose={vi.fn()} csrf="csrf" />);
    await waitFor(() => expect(screen.getByLabelText(/给进化 daemon 的指令/)).toBeInTheDocument());
    await user.type(screen.getByLabelText(/给进化 daemon 的指令/), "先跑 benchmark");
    await user.click(screen.getByRole("button", { name: "发送指令" }));
    expect(evolutionAction).toHaveBeenCalledWith("instruct", { text: "先跑 benchmark" }, "csrf");
    await user.click(screen.getByRole("button", { name: "立即运行" }));
    expect(evolutionAction).toHaveBeenCalledWith("run_now", {}, "csrf");
  });
});
