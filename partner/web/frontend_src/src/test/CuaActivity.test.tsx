import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CuaActivity } from "../components/CuaActivity";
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

describe("CuaActivity", () => {
  it("shows pending approvals with countdown and sends allow/deny reason", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    render(<CuaActivity approvals={[pending]} actions={[]} events={[]} serverOffset={0}
                         busy={{}} error="" onDecide={onDecide} />);
    expect(screen.getByText("notepad")).toBeInTheDocument();
    expect(screen.getByText("type")).toBeInTheDocument();
    expect(screen.getByText(/1 项待审批/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("审批理由"), "looks safe");
    await user.click(screen.getByRole("button", { name: "允许" }));
    expect(onDecide).toHaveBeenCalledWith("act_pending_1", true, "looks safe");
  });

  it("shows action status stream and latest screenshot preview", () => {
    render(<CuaActivity approvals={[]} actions={[done]} events={events} serverOffset={0}
                         busy={{}} error="" onDecide={vi.fn()} />);
    expect(screen.getByText("已完成")).toBeInTheDocument();
    expect(screen.getByText(/desktop · screenshot/)).toBeInTheDocument();
    const img = screen.getByRole("img", { name: /CUA 截图预览/ });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_done_1/screenshot");
    expect(screen.getByText(/最新截图/)).toBeInTheDocument();
    expect(screen.getByText(/审计事件流/)).toBeInTheDocument();
  });
});
