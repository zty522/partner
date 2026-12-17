import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MessageRow } from "../pages/Chat";
import type { CuaContext } from "../pages/Chat";
import { normalizeMessage } from "../lib/turn";
import type { ChatItem, BubbleView } from "../lib/turn";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];

function item(index: number): ChatItem {
  return normalizeMessage({ bubble: bubbles[index] }, index);
}

function cuaContext(overrides: Partial<CuaContext> = {}): CuaContext {
  return {
    actions: [],
    approvals: [],
    events: [],
    serverOffset: 0,
    deciding: {},
    error: "",
    onDecide: vi.fn(),
    onOpenImage: vi.fn(),
    ...overrides,
  };
}

describe("Chat MessageRow renders every flow through one Bubble", () => {
  it("renders legacy direct / iteration / CUA / guard as the same assistant bubble", () => {
    const { container } = render(
      <div>
        {[1, 2, 3].map((index) => (
          <MessageRow key={index} item={item(index)} onRetry={vi.fn()} cua={cuaContext()} />
        ))}
      </div>,
    );
    const cards = container.querySelectorAll(".work-card.bubble-partner");
    expect(cards).toHaveLength(3);
    expect(Array.from(cards).map((node) => node.getAttribute("data-flow"))).toEqual([
      "iteration",
      "computer_use",
      "guard",
    ]);
    expect(screen.getByRole("button", { name: /工作 已完成/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /电脑操作 已完成/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /安全边界/ })).toBeInTheDocument();
  });

  it("keeps user attachments and opens images in the shared viewer", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const userItem = item(4);
    render(<MessageRow item={userItem} onRetry={vi.fn()} cua={cuaContext({ onOpenImage })} />);
    const thumb = screen.getByRole("button", { name: /点开查看图片/ });
    expect(thumb.querySelector("img")).toBeTruthy();
    await user.click(thumb);
    expect(onOpenImage).toHaveBeenCalledWith(
      userItem.attachments[0].url,
      userItem.attachments[0].name,
      userItem.attachments[0].name,
    );
  });

  it("merges live CUA approvals/actions into the pending bubble and sends allow/deny", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    const onOpenImage = vi.fn();
    const pendingItem = { ...item(7), cua: null, images: [], flow_type: "direct" as const, title: "对话" };
    const approval = {
      action_id: "act_pending_1",
      app: "notepad",
      action: "type",
      session_id: `cua:${pendingItem.message_id}`,
      params_summary: { text: "hello" },
      status: "pending_approval",
      expires_at: Math.floor(Date.now() / 1000) + 90,
    };
    const doneAction = {
      action_id: "act_done_1",
      app: "desktop",
      action: "screenshot",
      session_id: `cua:${pendingItem.message_id}`,
      status: "done",
      finished_at: 100,
      screenshot_sha256: "abcdef",
      screenshot_url: "/api/cua/actions/act_done_1/screenshot?ts=100",
    };
    render(
      <MessageRow
        item={pendingItem}
        onRetry={vi.fn()}
        cua={cuaContext({ actions: [doneAction], approvals: [approval], onDecide, onOpenImage })}
      />,
    );
    // approval card is outside the fold and always visible/operable
    expect(screen.getByText(/电脑操作待审批/)).toBeInTheDocument();
    expect(screen.getByText("记事本")).toBeInTheDocument();
    const approvalBox = screen.getByTestId("cua-approvals");
    expect(approvalBox.closest(".work-trace")).toBeNull();
    // CUA screenshots are not repeated in the body grid; action rows start folded
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    expect(document.querySelector(".bubble-image-grid")).toBeNull();
    const actionHead = document.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(actionHead).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector(".cua-action-detail")).toBeNull();
    // expand the action row to reveal the screenshot, then open the viewer
    await user.click(actionHead);
    const img = screen.getByRole("img", { name: "桌面 截图" });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_done_1/screenshot");
    await user.click(screen.getByRole("button", { name: "点开查看 桌面 截图" }));
    expect(onOpenImage).toHaveBeenCalledWith(
      expect.stringContaining("/api/cua/actions/act_done_1/screenshot"),
      "桌面 截图",
      "桌面 截图",
    );
    await user.type(screen.getByLabelText("审批理由"), "ok");
    await user.click(screen.getByRole("button", { name: "允许" }));
    expect(onDecide).toHaveBeenCalledWith("act_pending_1", true, "ok");
  });

  it("opens an artifact image and copies/downloads artifacts", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const base = bubbles[1];
    const imageArtifact = {
      artifact_id: "art_img_1",
      name: "chart.png",
      url: "/api/artifacts/art_img_1/download",
      kind: "image_png",
      size_bytes: 2048,
      verified: true,
    };
    const withArtifact: BubbleView = {
      ...base,
      artifacts: [imageArtifact],
      images: [{ url: imageArtifact.url, name: "chart.png", source: "artifact" }],
    };
    render(
      <MessageRow
        item={normalizeMessage({ bubble: withArtifact }, 1)}
        onRetry={vi.fn()}
        cua={cuaContext({ onOpenImage })}
      />,
    );
    const download = screen.getByRole("link", { name: "下载" });
    expect(download.getAttribute("href")).toBe(imageArtifact.url);
    expect(download.getAttribute("download")).toBe("chart.png");
    await user.click(screen.getByRole("button", { name: "查看" }));
    expect(onOpenImage).toHaveBeenCalledWith(imageArtifact.url, "chart.png", "chart.png");
    await user.click(screen.getByRole("button", { name: "复制链接" }));
    expect(await navigator.clipboard.readText()).toBe(imageArtifact.url);
  });

  it("shows direct reply without 工作已完成 header and keeps retry on error", () => {
    const direct: BubbleView = { ...bubbles[1], message_id: "m_direct", role: "assistant", flow_type: "direct", title: "对话", final_text: "直接回答", status: "done", steps: [], artifacts: [], images: [], cua: null };
    const { rerender } = render(<MessageRow item={normalizeMessage({ bubble: direct }, 1)} onRetry={vi.fn()} cua={cuaContext()} />);
    expect(screen.getByText("直接回答")).toBeInTheDocument();
    expect(screen.queryByText(/工作已完成/)).toBeNull();
    const failed: BubbleView = { ...direct, status: "error", error: "boom" };
    const onRetry = vi.fn();
    rerender(<MessageRow item={normalizeMessage({ bubble: failed }, 1)} onRetry={onRetry} cua={cuaContext()} />);
    expect(screen.getByText(/执行失败：boom/)).toBeInTheDocument();
  });
});
