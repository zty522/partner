import { render, screen, within } from "@testing-library/react";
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

function headOf(card: Element): HTMLElement {
  return card.querySelector<HTMLElement>(".work-head")!;
}

describe("Chat MessageRow renders every flow through one Bubble", () => {
  it("renders legacy direct / iteration / CUA / guard as the same assistant bubble header (no flow label)", () => {
    const { container } = render(
      <div>
        {[1, 2, 3].map((index) => (
          <MessageRow key={index} item={item(index)} onRetry={vi.fn()} cua={cuaContext()} />
        ))}
      </div>,
    );
    const cards = Array.from(container.querySelectorAll<HTMLElement>(".work-card.bubble-partner"));
    expect(cards).toHaveLength(3);
    expect(cards.map((node) => node.getAttribute("data-flow"))).toEqual([
      "iteration",
      "computer_use",
      "guard",
    ]);
    const heads = cards.map((card) => headOf(card));
    for (const head of heads) {
      expect(head).toBeTruthy();
      expect(head.classList.contains("work-head")).toBe(true);
      expect(head.querySelector(".flow-label")).toBeNull();
      expect(head.textContent || "").not.toMatch(/工作|对话|电脑操作|安全边界/);
      expect(head.textContent || "").toContain("已完成");
      expect(head).toHaveAttribute("aria-expanded", "false");
    }
    expect(heads[0].querySelector(".work-events")!.textContent).toBe("2 个 flow · 8 个事件");
    expect(heads[1].querySelector(".work-events")!.textContent).toBe("1 个 flow · 7 个事件");
    expect(heads[2].querySelector(".work-events")!.textContent).toBe("1 个 flow · 98 个事件");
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
    // pending approvals moved out of the bubble into ApprovalDock above the composer
    expect(screen.queryByText(/电脑操作待审批/)).toBeNull();
    expect(screen.queryByTestId("cua-approvals")).toBeNull();
    expect(screen.queryByLabelText("审批理由")).toBeNull();
    expect(screen.getByText("等待审批后继续操作电脑。")).toBeInTheDocument();
    // CUA screenshots show in the message body grid (labelled 截图) ...
    const bodyGrid = document.querySelector(".bubble-image-grid") as HTMLElement;
    expect(bodyGrid).toBeTruthy();
    expect(bodyGrid.querySelectorAll("img")).toHaveLength(1);
    expect(bodyGrid.textContent).toContain("截图");
    // ... and are not duplicated inside the folded action detail
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    // unified header: no flow-kind label
    const card = document.querySelector(".work-card") as HTMLElement;
    const head = headOf(card);
    expect(head.textContent || "").not.toContain("电脑操作");
    expect(head).toHaveAttribute("aria-expanded", "true");
    // fallback trace: legacy step event + computer_use.run event (live action attached)
    const runRow = card.querySelector('[data-event-type="computer_use.run"]') as HTMLElement;
    expect(runRow).toBeTruthy();
    const runHead = runRow.querySelector(".flow-event-head") as HTMLButtonElement;
    expect(runHead).toHaveAttribute("aria-expanded", "false");
    expect(card.querySelector(".cua-action-head")).toBeNull();
    // expand the run event: action row starts folded
    await user.click(runHead);
    const actionHead = runRow.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(actionHead).toHaveAttribute("aria-expanded", "false");
    expect(runRow.querySelector(".cua-action-detail")).toBeNull();
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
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
    // no allow/deny buttons in the bubble; the pending action row stays readable
    expect(screen.queryByRole("button", { name: "允许" })).toBeNull();
    expect(onDecide).not.toHaveBeenCalled();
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

  it("direct reply uses the unified header + fold (no 工作/对话 label, no flow-label) and keeps retry on error", async () => {
    const user = userEvent.setup();
    const direct: BubbleView = {
      ...bubbles[1],
      message_id: "m_direct",
      role: "assistant",
      flow_type: "direct",
      title: "对话",
      final_text: "直接回答",
      status: "done",
      steps: [],
      artifacts: [],
      images: [],
      cua: null,
      plan: [],
      flows: [],
      trace: [],
      internal_flows: [],
      trace_version: undefined,
    };
    const { container, rerender } = render(
      <MessageRow item={normalizeMessage({ bubble: direct }, 1)} onRetry={vi.fn()} cua={cuaContext()} />,
    );
    expect(screen.getByText("直接回答")).toBeInTheDocument();
    expect(screen.queryByText(/工作已完成/)).toBeNull();
    const card = container.querySelector(".work-card") as HTMLElement;
    const head = headOf(card);
    expect(head.textContent).toContain("已完成");
    expect(head.textContent || "").not.toMatch(/对话|工作|电脑操作|安全边界/);
    expect(head.querySelector(".flow-label")).toBeNull();
    expect(head).not.toHaveAttribute("aria-expanded");
    expect(container.querySelector(".work-trace")).toBeNull();

    const failed: BubbleView = { ...direct, status: "error", error: "boom" };
    const onRetry = vi.fn();
    rerender(
      <MessageRow
        item={normalizeMessage({ bubble: failed }, 1)}
        onRetry={onRetry}
        cua={cuaContext()}
      />,
    );
    expect(screen.getByText(/执行失败：boom/)).toBeInTheDocument();
    expect(container.querySelector(".work-trace")).toBeNull();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("direct_answer renders through the same Bubble with plan + flow + 3 events", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <MessageRow item={item(8)} onRetry={vi.fn()} cua={cuaContext()} />,
    );
    const card = container.querySelector(".work-card") as HTMLElement;
    const head = headOf(card);
    expect(head.textContent).toContain("已完成");
    expect(head.textContent || "").not.toMatch(/对话|工作|电脑操作|安全边界/);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(head.querySelector(".flow-label")).toBeNull();
    expect(container.querySelector(".work-trace")).toBeNull();
    // final text is visible even when folded
    expect(container.querySelector(".work-result")!.textContent).toContain("直接回答");
    await user.click(head);
    expect(card.querySelector(".flow-plan")!.getAttribute("data-plan-kind")).toBe("entry");
    const box = card.querySelector('.flow-box[data-flow-name="direct_answer"]') as HTMLElement;
    expect(box).toBeTruthy();
    expect(box.querySelector(".flow-box-label")!.textContent).toBe("直接回复");
    const rows = Array.from(card.querySelectorAll<HTMLElement>(".flow-event-row"));
    expect(rows).toHaveLength(3);
    expect(rows.map((row) => row.getAttribute("data-event-type"))).toEqual([
      "interaction.entry_reply",
      "delivery.send_text",
      "delivery.verify",
    ]);
    for (const row of rows) {
      expect(within(row).getByRole("button")).toHaveAttribute("aria-expanded", "false");
    }
  });
});
