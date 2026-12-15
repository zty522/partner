import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImageViewer } from "../components/ImageViewer";
import { normalizeConversation } from "../lib/turn";

describe("bubble media normalization", () => {
  it("reads attachments and the per-bubble CUA trace from message extra", () => {
    const items = normalizeConversation({
      messages: [
        {
          message_id: "m1", role: "user", text: "看图", ts: "t", status: "done",
          extra: {
            attachments: [
              { name: "a.png", size: 1234, content_type: "image/png", is_image: true, url: "/api/chat/c1/uploads/x_a.png" },
              { name: "b.pdf", size: 99, content_type: "application/pdf", is_image: false, url: "/api/chat/c1/uploads/x_b.pdf" },
            ],
          },
        },
        {
          message_id: "m2", role: "assistant", text: "完成", ts: "t2", status: "done",
          extra: {
            cua: {
              session_id: "cua:m2",
              actions: [
                { action_id: "act_1", app: "notepad", action: "type", status: "done", result: "typed 5 chars" },
                { action_id: "act_2", app: "desktop", action: "screenshot", status: "done", screenshot_sha256: "abc", finished_at: 100 },
              ],
            },
          },
        },
      ],
    });
    expect(items[0].attachments).toHaveLength(2);
    expect(items[0].attachments?.[0]).toMatchObject({ isImage: true, url: "/api/chat/c1/uploads/x_a.png" });
    expect(items[0].attachments?.[1]).toMatchObject({ isImage: false, name: "b.pdf" });
    expect(items[1].cua?.actions).toHaveLength(2);
    expect(items[1].cua?.actions?.[1].action).toBe("screenshot");
    expect(items[1].cua?.session_id).toBe("cua:m2");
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
