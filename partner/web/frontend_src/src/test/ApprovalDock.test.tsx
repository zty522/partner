import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalDock } from "../components/ApprovalDock";
import type { ApprovalRecord, CuaAction } from "../lib/api";

afterEach(() => cleanup());

function cuaPending(overrides: Partial<CuaAction> = {}): CuaAction {
  return {
    action_id: "act_dock_1",
    app: "excel",
    action: "open",
    session_id: "cua:msg_1",
    params_summary: { path: "C:\\Users\\demo\\Desktop\\新建表格.xlsx" },
    status: "pending_approval",
    // Manual CUA approvals never auto-expire/auto-close: expires_at == 0 means
    // "wait for the user" (no countdown, stays until 允许/拒绝).
    expires_at: 0,
    ...overrides,
  } as CuaAction;
}

function genericPending(overrides: Partial<ApprovalRecord> = {}): ApprovalRecord {
  return {
    approval_id: "appr_1",
    tool: "fs_write",
    preview: "write notes.md",
    created_at: Math.floor(Date.now() / 1000),
    expires_at: Math.floor(Date.now() / 1000) + 90,
    status: "pending",
    ...overrides,
  } as ApprovalRecord;
}

describe("ApprovalDock above the composer", () => {
  it("renders nothing when there are no pending approvals or errors", () => {
    const { container } = render(
      <ApprovalDock
        approvals={[]}
        onDecideApproval={vi.fn()}
        cuaApprovals={[]}
        onDecideCua={vi.fn()}
      />,
    );
    expect(container.querySelector('[data-testid="approval-dock"]')).toBeNull();
  });

  it("renders a pending CUA action with Chinese app/action, params, no countdown and fixed web reasons", async () => {
    const user = userEvent.setup();
    const onDecideCua = vi.fn();
    render(
      <ApprovalDock
        approvals={[]}
        onDecideApproval={vi.fn()}
        cuaApprovals={[cuaPending()]}
        onDecideCua={onDecideCua}
      />,
    );
    const dock = screen.getByTestId("approval-dock");
    expect(within(dock).getByText("需要你审批")).toBeInTheDocument();
    expect(within(dock).getByText("1 项等待处理")).toBeInTheDocument();
    const card = screen.getByTestId("cua-dock-approval");
    expect(card.getAttribute("data-action-id")).toBe("act_dock_1");
    expect(card.getAttribute("data-app")).toBe("excel");
    expect(card.getAttribute("data-action")).toBe("open");
    expect(within(card).getByText("电脑操作")).toBeInTheDocument();
    expect(within(card).getByText("Excel")).toBeInTheDocument();
    expect(within(card).getByText("打开文件")).toBeInTheDocument();
    expect(within(card).getByText("path")).toBeInTheDocument();
    expect(within(card).getByText(/新建表格\.xlsx/)).toBeInTheDocument();
    // manual approvals never auto-expire: no countdown, no "自动拒绝" wording
    expect(within(card).getByText("等待你处理")).toBeInTheDocument();
    expect(within(card).queryByText(/自动拒绝/)).toBeNull();
    expect(within(card).getByText(/允许后由已配对的本地桥执行该动作/)).toBeInTheDocument();

    await user.click(within(card).getByTestId("cua-dock-allow"));
    expect(onDecideCua).toHaveBeenCalledWith("act_dock_1", true, "网页手动批准");
    await user.click(within(card).getByTestId("cua-dock-deny"));
    expect(onDecideCua).toHaveBeenCalledWith("act_dock_1", false, "网页手动拒绝");
  });

  it("keeps a countdown only for a legacy non-zero CUA expires_at (auto-expiring actions)", () => {
    render(
      <ApprovalDock
        approvals={[]}
        onDecideApproval={vi.fn()}
        cuaApprovals={[cuaPending({ expires_at: Math.floor(Date.now() / 1000) + 90 })]}
        onDecideCua={vi.fn()}
      />,
    );
    const card = screen.getByTestId("cua-dock-approval");
    expect(within(card).getByText(/秒后自动拒绝/)).toBeInTheDocument();
  });

  it("stacks multiple CUA approvals and keeps generic tool approvals in the same dock", async () => {
    const user = userEvent.setup();
    const onDecideCua = vi.fn();
    const onDecideApproval = vi.fn();
    render(
      <ApprovalDock
        approvals={[genericPending()]}
        onDecideApproval={onDecideApproval}
        cuaApprovals={[
          cuaPending({ action_id: "act_1", app: "excel", action: "open" }),
          cuaPending({ action_id: "act_2", app: "excel", action: "screenshot", params_summary: {} }),
        ]}
        onDecideCua={onDecideCua}
      />,
    );
    const dock = screen.getByTestId("approval-dock");
    expect(within(dock).getByText("3 项等待处理")).toBeInTheDocument();
    expect(screen.getAllByTestId("cua-dock-approval")).toHaveLength(2);
    expect(screen.getAllByText("Excel")).toHaveLength(2);
    expect(screen.getAllByText("打开文件").length).toBeGreaterThan(0);
    expect(screen.getAllByText("截图").length).toBeGreaterThan(0);
    const generic = screen.getByTestId("approval-dock-generic");
    expect(within(generic).getByText("fs_write")).toBeInTheDocument();
    await user.click(within(generic).getByRole("button", { name: "允许" }));
    expect(onDecideApproval).toHaveBeenCalledWith("appr_1", true);
    await user.click(within(generic).getByRole("button", { name: "拒绝" }));
    expect(onDecideApproval).toHaveBeenCalledWith("appr_1", false);
  });
});
