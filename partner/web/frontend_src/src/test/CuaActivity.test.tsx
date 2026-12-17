import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CuaTrace } from "../components/CuaActivity";
import type { CuaAction, CuaEvent } from "../lib/api";

const pending: CuaAction = {
  action_id: "act_pending_1", app: "notepad", action: "type",
  params_summary: { text: "hello" }, status: "pending_approval",
  expires_at: Math.floor(Date.now() / 1000) + 90,
};

const done: CuaAction = {
  action_id: "act_done_1", app: "desktop", action: "screenshot",
  status: "done", finished_at: 100, screenshot_sha256: "abcdef0123456789",
  screenshot: { sha256: "abcdef0123456789" },
};

const events: CuaEvent[] = [
  { ts: 1, event: "requested", action_id: "act_pending_1", app: "notepad", action: "type", status: "pending_approval" },
  { ts: 2, event: "completed", action_id: "act_done_1", app: "desktop", action: "screenshot", status: "done" },
];

describe("CuaTrace (inside a bubble)", () => {
  it("shows pending approvals with countdown and sends allow/deny reason", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    render(<CuaTrace approvals={[pending]} actions={[]} events={[]} serverOffset={0}
                      busy={{}} error="" pending onDecide={onDecide} />);
    expect(screen.getByText("记事本")).toBeInTheDocument();
    expect(screen.getByText("输入文字")).toBeInTheDocument();
    expect(screen.getByText(/电脑操作待审批/)).toBeInTheDocument();
    expect(screen.getByText(/秒后自动拒绝/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("审批理由"), "looks safe");
    await user.click(screen.getByRole("button", { name: "允许" }));
    expect(onDecide).toHaveBeenCalledWith("act_pending_1", true, "looks safe");
  });

  it("shows action status stream; each action is a 2nd-level fold that reveals screenshot/result", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const { container } = render(<CuaTrace actions={[done]} events={events} serverOffset={0}
                      busy={{}} error="" onDecide={vi.fn()} onOpenImage={onOpenImage} />);
    expect(screen.getByText("已完成")).toBeInTheDocument();
    expect(screen.getByText("桌面 · 截图")).toBeInTheDocument();
    // collapsed by default: no detail, no screenshot, no result
    const head = container.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".cua-action-detail")).toBeNull();
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    expect(screen.queryByText("具体执行")).toBeNull();
    // audit events remain reachable (default-collapsed details)
    expect(screen.getByText(/审计事件/)).toBeInTheDocument();

    await user.click(head);
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("具体执行")).toBeInTheDocument();
    expect(screen.getByText("（无参数）")).toBeInTheDocument();
    const img = screen.getByRole("img", { name: "桌面 截图" });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_done_1/screenshot");
    await user.click(screen.getByRole("button", { name: /点开查看 桌面 截图/ }));
    expect(onOpenImage).toHaveBeenCalledWith(
      expect.stringContaining("/api/cua/actions/act_done_1/screenshot"), "桌面 截图");
    // fold again
    await user.click(head);
    expect(container.querySelector(".cua-action-detail")).toBeNull();
  });
});
