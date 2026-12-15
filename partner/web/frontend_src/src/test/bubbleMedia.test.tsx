import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImageViewer } from "../components/ImageViewer";
import { normalizeConversation, applyLiveCua } from "../lib/turn";
import type { BubbleView } from "../lib/turn";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];

describe("bubble media normalization (BubbleView only)", () => {
  it("reads user attachments and CUA images from messages[].bubble", () => {
    const items = normalizeConversation({
      messages: [
        { message_id: "m1", bubble: bubbles[4] },
        { message_id: "m2", bubble: bubbles[2] },
      ],
    });
    expect(items[0].attachments).toHaveLength(1);
    expect(items[0].attachments[0]).toMatchObject({ is_image: true });
    expect(items[0].images).toHaveLength(1);
    expect(items[1].cua?.actions).toHaveLength(2);
    expect(items[1].cua?.actions?.[1].action).toBe("screenshot");
    expect(items[1].images[0]).toMatchObject({ source: "cua", action_id: "act_08f391354074" });
  });

  it("overlays live CUA approvals/actions onto a pending bubble by session label", () => {
    const base: BubbleView = { ...bubbles[7], cua: null, images: [] };
    const messageId = base.message_id;
    const approval = {
      action_id: "act_live_pending",
      app: "notepad",
      action: "type",
      session_id: `cua:${messageId}`,
      status: "pending_approval",
      expires_at: Math.floor(Date.now() / 1000) + 60,
    };
    const done = {
      action_id: "act_live_shot",
      app: "desktop",
      action: "screenshot",
      session_id: `cua:${messageId}`,
      status: "done",
      finished_at: 200,
      screenshot_sha256: "abc",
    };
    const merged = applyLiveCua(base, { actions: [done], approvals: [approval] }, messageId);
    expect(merged.flow_type).toBe("computer_use");
    expect(merged.cua?.actions.map((a) => a.action_id)).toEqual(["act_live_shot"]);
    expect(merged.cua?.approvals.map((a) => a.action_id)).toEqual(["act_live_pending"]);
    expect(merged.images.some((img) => img.url.includes("/api/cua/actions/act_live_shot/screenshot"))).toBe(true);
    // unrelated session is ignored
    const other = applyLiveCua(base, { actions: [{ ...done, session_id: "cua:other" }], approvals: [] }, messageId);
    expect(other.cua).toBeNull();
    expect(other.flow_type).toBe(base.flow_type);
  });
});

describe("ImageViewer", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("offers copy, download and close controls", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { write },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        blob: async () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }),
      }),
    );
    vi.stubGlobal(
      "ClipboardItem",
      class {
        items: Record<string, Blob>;
        constructor(items: Record<string, Blob>) {
          this.items = items;
        }
      },
    );
    render(
      <ImageViewer
        image={{ src: "/api/chat/c1/uploads/x_a.png", alt: "测试截图", name: "测试截图.png" }}
        onClose={onClose}
      />,
    );
    const download = screen.getByRole("link", { name: "下载" });
    expect(download.getAttribute("download")).toBe("测试截图.png");
    expect(download.getAttribute("href")).toBe("/api/chat/c1/uploads/x_a.png");
    await user.click(screen.getByRole("button", { name: "复制图片" }));
    expect(write).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("已复制")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "关闭" }));
    expect(onClose).toHaveBeenCalled();
  });
});
