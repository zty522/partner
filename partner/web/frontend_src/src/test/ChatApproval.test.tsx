// Composer approval mode + ApprovalDock placement (Chat page).
//
// 2026-12-17: manual/auto segmented control next to 附件; pending CUA approvals
// render in ApprovalDock directly above .chat-composer, never inside a bubble.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mockApi = vi.hoisted(() => ({
  healthz: vi.fn(async () => ({ ok: true })),
  models: vi.fn(async () => ({ default: "fake-model", models: [{ id: "fake-model", label: "fake-model" }] })),
  listConversations: vi.fn(async () => ({ conversations: [], total: 0, has_more: false })),
  listApprovals: vi.fn(async () => ({ approvals: [], server_time: Math.floor(Date.now() / 1000) })),
  cuaStatus: vi.fn(async () => ({ enabled: true })),
  cuaApprovals: vi.fn(async () => ({ approvals: [], server_time: Math.floor(Date.now() / 1000) })),
  cuaActions: vi.fn(async () => ({ actions: [] })),
  cuaEvents: vi.fn(async () => ({ events: [] })),
  decideApproval: vi.fn(async () => ({ ok: true })),
  decideCuaApproval: vi.fn(async () => ({ ok: true })),
  postTurn: vi.fn(async () => ({ conversation_id: "conv_test", job_id: "job_test" })),
  getConversation: vi.fn(async () => ({ conversation_id: "conv_test", title: "新对话", messages: [] })),
  renameConversation: vi.fn(async () => ({ ok: true })),
  finalizeTurn: vi.fn(async () => ({ ok: true })),
  workResult: vi.fn(async () => ({ result: null })),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, ...mockApi } };
});

import { Chat } from "../pages/Chat";

const approval = {
  action_id: "act_chat_1",
  app: "excel",
  action: "open",
  session_id: "cua:msg_1",
  params_summary: { path: "C:\\Users\\demo\\Desktop\\新建表格.xlsx" },
  status: "pending_approval",
  expires_at: Math.floor(Date.now() / 1000) + 90,
};

beforeEach(() => {
  window.localStorage.clear();
  vi.clearAllMocks();
  mockApi.cuaApprovals.mockResolvedValue({ approvals: [], server_time: Math.floor(Date.now() / 1000) });
  mockApi.postTurn.mockResolvedValue({ conversation_id: "conv_test", job_id: "job_test" });
});

afterEach(() => cleanup());

describe("Chat approval mode + dock", () => {
  it("defaults to 手动审批, toggles to 自动审批, persists to localStorage, and sends cua_approval_mode with /api/turn", async () => {
    const user = userEvent.setup();
    render(<Chat csrf="csrf-test" />);
    const manual = await screen.findByTestId("cua-approval-mode-manual");
    const auto = screen.getByTestId("cua-approval-mode-auto");
    expect(manual).toHaveAttribute("aria-checked", "true");
    expect(auto).toHaveAttribute("aria-checked", "false");
    expect(window.localStorage.getItem("partner.cuaApprovalMode")).toBe("manual");
    // segmented control sits in the composer bar next to 附件
    const composerBar = manual.closest(".composer-bar") as HTMLElement;
    expect(composerBar).toBeTruthy();
    expect(composerBar.querySelector(".attach-btn")).toBeTruthy();

    await user.click(auto);
    expect(auto).toHaveAttribute("aria-checked", "true");
    expect(manual).toHaveAttribute("aria-checked", "false");
    expect(window.localStorage.getItem("partner.cuaApprovalMode")).toBe("auto");

    const box = screen.getByPlaceholderText(/说你要做什么/);
    await user.type(box, "把 Excel 打开截张图给我");
    await user.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(mockApi.postTurn).toHaveBeenCalledTimes(1));
    const [body, csrf] = mockApi.postTurn.mock.calls[0] as unknown as [Record<string, unknown>, string];
    expect(csrf).toBe("csrf-test");
    expect(body.cua_approval_mode).toBe("auto");
    expect(body.message).toBe("把 Excel 打开截张图给我");
  });

  it("restores 自动审批 from localStorage and sends it without retoggling", async () => {
    window.localStorage.setItem("partner.cuaApprovalMode", "auto");
    const user = userEvent.setup();
    render(<Chat csrf="csrf-test" />);
    const auto = await screen.findByTestId("cua-approval-mode-auto");
    expect(auto).toHaveAttribute("aria-checked", "true");
    await user.type(screen.getByPlaceholderText(/说你要做什么/), "再来一次");
    await user.click(screen.getByRole("button", { name: "发送" }));
    await waitFor(() => expect(mockApi.postTurn).toHaveBeenCalled());
    const body = (mockApi.postTurn.mock.calls[0] as unknown as [Record<string, unknown>])[0];
    expect(body.cua_approval_mode).toBe("auto");
  });

  it("renders a pending CUA approval in ApprovalDock directly above .chat-composer and sends fixed web reasons", async () => {
    const user = userEvent.setup();
    mockApi.cuaApprovals.mockResolvedValue({
      approvals: [approval],
      server_time: Math.floor(Date.now() / 1000),
    });
    const { container } = render(<Chat csrf="csrf-test" />);
    const dock = await screen.findByTestId("approval-dock");
    const composer = container.querySelector(".chat-composer") as HTMLElement;
    expect(composer).toBeTruthy();
    // dock comes immediately before the composer in the main column
    expect(dock.nextElementSibling).toBe(composer);
    expect(container.querySelector(".work-trace [data-testid='cua-approvals']")).toBeNull();
    expect(container.querySelector(".chat-thread [data-testid='approval-dock']")).toBeNull();
    expect(screen.getByText("需要你审批")).toBeInTheDocument();
    expect(screen.getByText("Excel")).toBeInTheDocument();
    expect(screen.getByText("打开文件")).toBeInTheDocument();
    expect(screen.getByText(/新建表格\.xlsx/)).toBeInTheDocument();

    await user.click(screen.getByTestId("cua-dock-allow"));
    await waitFor(() =>
      expect(mockApi.decideCuaApproval).toHaveBeenCalledWith("act_chat_1", true, "网页手动批准", "csrf-test"),
    );
    await user.click(screen.getByTestId("cua-dock-deny"));
    await waitFor(() =>
      expect(mockApi.decideCuaApproval).toHaveBeenCalledWith("act_chat_1", false, "网页手动拒绝", "csrf-test"),
    );
  });
});
