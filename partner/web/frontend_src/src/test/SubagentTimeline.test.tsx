import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  SubagentTimeline,
  formatWaitMinutes,
  statusLabel,
  type SubagentApproval,
  type SubagentRow,
} from "../components/SubagentTimeline";

afterEach(() => cleanup());

// Fixed clock: 2026-12-17T17:00:00+08:00 in epoch ms.
const NOW_MS = 1_797_500_400_000;
const NOW_SEC = NOW_MS / 1000;

function row(overrides: Partial<SubagentRow> = {}): SubagentRow {
  return {
    id: "sub_1",
    name: "parent/research",
    parent: "parent",
    title: "研究",
    status: "running",
    child_session_id: "sess_child_1",
    parent_session_id: "sess_parent",
    requires_human: false,
    ...overrides,
  };
}

function approval(overrides: Partial<SubagentApproval> = {}): SubagentApproval {
  return {
    approval_id: "sap_1",
    subagent_id: "sub_2",
    agent_name: "parent/write",
    agent_title: "写作",
    status: "pending",
    kind: "completion",
    requires_human: false,
    result_preview: "完成：草稿已写好",
    created_at: NOW_SEC - 180,
    ...overrides,
  };
}

function baseProps(overrides: Record<string, unknown> = {}) {
  return {
    subagents: [] as SubagentRow[],
    approvals: [] as SubagentApproval[],
    serverTime: NOW_SEC,
    nowMs: NOW_MS,
    onApprove: vi.fn(),
    onReject: vi.fn(),
    onInterrupt: vi.fn(),
    onCancel: vi.fn(),
    onSelect: vi.fn(),
    ...overrides,
  };
}

function rowEl(agent: string): HTMLElement {
  const el = document.querySelector<HTMLElement>(
    `[data-testid="subagent-row"][data-agent="${agent}"]`,
  );
  if (!el) throw new Error(`row not found: ${agent}`);
  return el;
}

describe("formatWaitMinutes / statusLabel", () => {
  it("formats waiting minutes and Chinese state labels", () => {
    expect(formatWaitMinutes(0)).toBe("等待 <1 分钟");
    expect(formatWaitMinutes(59)).toBe("等待 <1 分钟");
    expect(formatWaitMinutes(60)).toBe("等待 1 分钟");
    expect(formatWaitMinutes(180)).toBe("等待 3 分钟");
    expect(formatWaitMinutes(125)).toBe("等待 2 分钟");
    expect(formatWaitMinutes(-5)).toBe("等待 <1 分钟");
    expect(statusLabel("queued")).toBe("开始");
    expect(statusLabel("running")).toBe("运行中");
    expect(statusLabel("waiting")).toBe("等待");
    expect(statusLabel("waiting_parent_approval")).toBe("审批中");
    expect(statusLabel("approved")).toBe("完成");
    expect(statusLabel("done")).toBe("完成");
    expect(statusLabel("failed")).toBe("失败");
    expect(statusLabel("cancelled")).toBe("取消");
    expect(statusLabel("rejected")).toBe("已拒绝");
    expect(statusLabel("interrupted")).toBe("已中断");
  });
});

describe("SubagentTimeline HUD", () => {
  it("renders nothing when there are no subagents and no connection problem", () => {
    const { container } = render(<SubagentTimeline {...baseProps()} />);
    expect(container.querySelector('[data-testid="subagent-timeline"]')).toBeNull();
  });

  it("renders one branch per subagent under the parent line, with states and wait minutes", () => {
    const a = row({
      id: "sub_a",
      name: "parent/research",
      title: "调研",
      status: "running",
      child_session_id: "sess_child_a",
    });
    const b = row({
      id: "sub_b",
      name: "parent/write",
      title: "写作",
      status: "waiting_parent_approval",
      approval_id: "sap_1",
      child_session_id: "sess_child_b",
      waiting_since: NOW_SEC - 180,
    });
    const props = baseProps({
      subagents: [a, b],
      approvals: [approval({ approval_id: "sap_1", agent_name: b.name, result_preview: "完成：草稿已写好" })],
    });
    const { container } = render(<SubagentTimeline {...props} />);

    const timeline = screen.getByTestId("subagent-timeline");
    expect(within(timeline).getByText("子 agent")).toBeInTheDocument();
    // running child counts as active; the child awaiting approval is not "active"
    // (it holds no execution slot) but is reported as awaiting approval.
    expect(within(timeline).getByText(/1 个进行中（运行中 1）/)).toBeInTheDocument();
    expect(within(timeline).getByText(/1 项待审批/)).toBeInTheDocument();

    // Parent line: still working because a child is running.
    const parent = screen.getByTestId("subagent-parent");
    expect(parent.getAttribute("data-working")).toBe("1");
    expect(within(parent).getByText("父会话 parent")).toBeInTheDocument();
    expect(within(parent).getByTestId("subagent-parent-state")).toHaveTextContent("继续工作中");

    // Branch rows: parent-child relation + states.
    const rowA = rowEl("parent/research");
    expect(rowA.getAttribute("data-parent")).toBe("parent");
    expect(rowA.getAttribute("data-status")).toBe("running");
    expect(within(rowA).getByTestId("subagent-status")).toHaveTextContent("运行中");
    expect(within(rowA).getByText("调研")).toBeInTheDocument();
    expect(container.querySelectorAll('[data-testid="subagent-row"]')).toHaveLength(2);

    const rowB = rowEl("parent/write");
    expect(within(rowB).getByTestId("subagent-status")).toHaveTextContent("审批中");
    // 3 minutes waiting (computed from waiting_since / nowMs).
    expect(within(rowB).getByTestId("subagent-wait")).toHaveTextContent("等待 3 分钟");

    // Approval card is attached to the waiting child with preview + decision buttons.
    const card = screen.getByTestId("subagent-approval");
    expect(card.getAttribute("data-approval-id")).toBe("sap_1");
    expect(within(card).getByText("待父代理审批")).toBeInTheDocument();
    expect(within(card).getByTestId("subagent-approval-preview")).toHaveTextContent("完成：草稿已写好");
    expect(within(card).getByRole("button", { name: "允许" })).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: "拒绝" })).toBeInTheDocument();
    expect(within(card).getByTestId("subagent-wait")).toHaveTextContent("等待 3 分钟");
  });

  it("clicking a node jumps to the child session/message via onSelect", async () => {
    const user = userEvent.setup();
    const child = row({ name: "parent/research", child_session_id: "sess_child_42", status: "running" });
    const onSelect = vi.fn();
    render(<SubagentTimeline {...baseProps({ subagents: [child], onSelect })} />);
    const node = within(rowEl("parent/research")).getByTestId("subagent-node");
    expect(node.getAttribute("title")).toContain("sess_child_42");
    await user.click(node);
    expect(onSelect).toHaveBeenCalledTimes(1);
    const selected = onSelect.mock.calls[0][0] as SubagentRow;
    expect(selected.name).toBe("parent/research");
    expect(selected.child_session_id).toBe("sess_child_42");
  });

  it("wires parent allow/reject actions and passes rejection feedback", async () => {
    const user = userEvent.setup();
    const waitRow = row({
      id: "sub_b",
      name: "parent/write",
      status: "waiting_parent_approval",
      approval_id: "sap_1",
    });
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(
      <SubagentTimeline
        {...baseProps({
          subagents: [waitRow],
          approvals: [approval()],
          onApprove,
          onReject,
        })}
      />,
    );
    const card = screen.getByTestId("subagent-approval");
    await user.click(within(card).getByTestId("subagent-approve"));
    expect(onApprove).toHaveBeenCalledWith("sap_1", {
      actor: "parent",
      reason: "HUD 父代理批准",
    });

    await user.type(within(card).getByTestId("subagent-feedback"), "请补充数据来源");
    await user.click(within(card).getByTestId("subagent-reject"));
    expect(onReject).toHaveBeenCalledWith("sap_1", {
      actor: "parent",
      reason: "HUD 父代理拒绝",
      feedback: "请补充数据来源",
    });
  });

  it("marks high-risk approvals 需人工审批 and sends actor=human", async () => {
    const user = userEvent.setup();
    const waitRow = row({
      id: "sub_b",
      name: "parent/cleanup",
      title: "清理",
      status: "waiting_parent_approval",
      requires_human: true,
      approval_id: "sap_risk",
    });
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(
      <SubagentTimeline
        {...baseProps({
          subagents: [waitRow],
          approvals: [approval({
            approval_id: "sap_risk",
            agent_name: waitRow.name,
            kind: "high_risk",
            requires_human: true,
            reason: "high-risk result requires human approval",
          })],
          onApprove,
          onReject,
        })}
      />,
    );
    const rowNode = rowEl("parent/cleanup");
    expect(within(rowNode).getByTestId("subagent-human-badge")).toHaveTextContent("需人工审批");
    const card = screen.getByTestId("subagent-approval");
    expect(card.getAttribute("data-requires-human")).toBe("1");
    expect(within(card).getByTestId("subagent-human-badge")).toHaveTextContent("需人工审批");
    expect(within(card).getByTestId("subagent-human-hint")).toHaveTextContent(/不能由父代理自行批准/);
    expect(within(card).queryByRole("button", { name: "允许" })).toBeNull();

    await user.click(within(card).getByRole("button", { name: "人工允许" }));
    expect(onApprove).toHaveBeenCalledWith("sap_risk", {
      actor: "human",
      reason: "HUD 人工批准",
    });
    await user.click(within(card).getByRole("button", { name: "人工拒绝" }));
    expect(onReject).toHaveBeenCalledWith("sap_risk", {
      actor: "human",
      reason: "HUD 人工拒绝",
      feedback: "",
    });
  });

  it("wires interrupt/cancel actions on an active child", async () => {
    const user = userEvent.setup();
    const running = row({ name: "parent/research", status: "running" });
    const onInterrupt = vi.fn();
    const onCancel = vi.fn();
    render(
      <SubagentTimeline
        {...baseProps({ subagents: [running], onInterrupt, onCancel })}
      />,
    );
    const rowNode = rowEl("parent/research");
    await user.click(within(rowNode).getByTestId("subagent-interrupt"));
    expect(onInterrupt).toHaveBeenCalledWith("parent/research");
    await user.click(within(rowNode).getByTestId("subagent-cancel"));
    expect(onCancel).toHaveBeenCalledWith("parent/research");
  });

  it("disables approval buttons while a decision is in flight", () => {
    const waitRow = row({
      id: "sub_b",
      name: "parent/write",
      status: "waiting_parent_approval",
      approval_id: "sap_1",
    });
    render(
      <SubagentTimeline
        {...baseProps({
          subagents: [waitRow],
          approvals: [approval()],
          deciding: { sap_1: true },
        })}
      />,
    );
    const card = screen.getByTestId("subagent-approval");
    expect(within(card).getByTestId("subagent-approve")).toBeDisabled();
    expect(within(card).getByTestId("subagent-reject")).toBeDisabled();
    expect(within(card).getByTestId("subagent-approve")).toHaveTextContent("处理中…");
  });

  it("shows disconnected red-X globally and per row", () => {
    const running = row({ name: "parent/research", status: "running" });
    const stale = row({
      id: "sub_x",
      name: "parent/stale",
      status: "waiting",
      disconnected: true,
    });
    const { container } = render(
      <SubagentTimeline
        {...baseProps({ subagents: [running, stale], disconnected: true })}
      />,
    );
    expect(screen.getByTestId("subagent-disconnected").textContent).toBe("✕");
    expect(screen.getByTestId("subagent-disconnected-header")).toHaveTextContent("连接断开");
    // Each row also shows the red-X marker + 连接断开.
    expect(within(rowEl("parent/research")).getByTestId("subagent-row-disconnected")).toHaveTextContent("连接断开");
    expect(within(rowEl("parent/stale")).getByTestId("subagent-row-disconnected")).toHaveTextContent("连接断开");
    const redXs = container.querySelectorAll('[data-testid^="subagent-disconnected-row-"]');
    expect(redXs).toHaveLength(2);
    for (const marker of Array.from(redXs)) {
      expect(marker.textContent).toBe("✕");
    }
    // The rows are still rendered from the last snapshot (stale-state hint).
    expect(container.querySelectorAll('[data-testid="subagent-row"]')).toHaveLength(2);
  });

  it("shows parent still working when forced, and idle when no child is active", () => {
    const waitingRow = row({
      name: "parent/write",
      status: "waiting_parent_approval",
      approval_id: "sap_1",
    });
    const { rerender } = render(
      <SubagentTimeline {...baseProps({ subagents: [waitingRow], approvals: [approval()] })} />,
    );
    // No active child -> parent line idle by default (parent may be waiting for approval).
    expect(screen.getByTestId("subagent-parent").getAttribute("data-working")).toBe("0");
    expect(screen.getByTestId("subagent-parent-state")).toHaveTextContent("空闲");

    rerender(
      <SubagentTimeline
        {...baseProps({
          subagents: [waitingRow],
          approvals: [approval()],
          parentWorking: true,
        })}
      />,
    );
    expect(screen.getByTestId("subagent-parent").getAttribute("data-working")).toBe("1");
    expect(screen.getByTestId("subagent-parent-state")).toHaveTextContent("继续工作中");
    expect(screen.getByText("父对话未被阻塞")).toBeInTheDocument();
  });

  it("renders terminal states (完成/失败/取消/已拒绝) and accepted badge", () => {
    const done = row({ id: "d", name: "parent/done", status: "approved", title: "完成项" });
    const failedRow = row({ id: "f", name: "parent/failed", status: "failed", error: "ERR_AGENT_LOOP: boom" });
    const cancelled = row({ id: "c", name: "parent/cancelled", status: "cancelled" });
    const rejected = row({ id: "r", name: "parent/rejected", status: "rejected" });
    render(
      <SubagentTimeline
        {...baseProps({ subagents: [done, failedRow, cancelled, rejected] })}
      />,
    );
    expect(within(rowEl("parent/done")).getByTestId("subagent-status")).toHaveTextContent("完成");
    expect(within(rowEl("parent/done")).getByTestId("subagent-accepted")).toHaveTextContent("已接受");
    expect(within(rowEl("parent/failed")).getByTestId("subagent-status")).toHaveTextContent("失败");
    expect(within(rowEl("parent/failed")).getByTestId("subagent-error")).toHaveTextContent("ERR_AGENT_LOOP: boom");
    expect(within(rowEl("parent/cancelled")).getByTestId("subagent-status")).toHaveTextContent("取消");
    expect(within(rowEl("parent/rejected")).getByTestId("subagent-status")).toHaveTextContent("已拒绝");
    // Terminal rows expose no interrupt/cancel actions.
    expect(within(rowEl("parent/done")).queryByTestId("subagent-cancel")).toBeNull();
    expect(within(rowEl("parent/failed")).queryByTestId("subagent-cancel")).toBeNull();
  });

  it("renders nested children with indentation and a synthesized parent line when parents prop is absent", () => {
    const child = row({ name: "lead/research", parent: "lead", depth: 1, status: "running" });
    render(<SubagentTimeline {...baseProps({ subagents: [child], parents: [] })} />);
    const parent = screen.getByTestId("subagent-parent");
    expect(parent.getAttribute("data-parent")).toBe("lead");
    expect(within(parent).getByText("父会话 lead")).toBeInTheDocument();
    expect(within(parent).getByTestId("subagent-parent-state")).toHaveTextContent("继续工作中");
  });

  it("renders an orphan approval even when its row is missing from the snapshot", async () => {
    const user = userEvent.setup();
    const onApprove = vi.fn();
    render(
      <SubagentTimeline
        {...baseProps({
          subagents: [],
          approvals: [approval({ approval_id: "sap_orphan", agent_name: "parent/ghost" })],
          onApprove,
        })}
      />,
    );
    const card = screen.getByTestId("subagent-approval");
    expect(card.getAttribute("data-approval-id")).toBe("sap_orphan");
    await user.click(within(card).getByTestId("subagent-approve"));
    expect(onApprove).toHaveBeenCalledWith("sap_orphan", expect.objectContaining({ actor: "parent" }));
  });
});
