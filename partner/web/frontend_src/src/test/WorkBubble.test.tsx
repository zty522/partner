import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WorkBubble } from "../components/WorkBubble";
import { normalizeMessage } from "../lib/turn";
import type { BubbleView } from "../lib/turn";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];
const iteration = bubbles[1];
const cuaDone = bubbles[2];
const guard = bubbles[3];
const missingJob = bubbles[6];

function legacyDirect(): BubbleView {
  return {
    schema_version: 1,
    message_id: "msg_legacy_direct",
    role: "assistant",
    flow_type: "direct",
    title: "对话",
    final_text: "你好，这是一个直接回复。",
    text: "你好，这是一个直接回复。",
    ts: "2026-12-10T12:00:00+08:00",
    status: "done",
    error: "",
    elapsed: null,
    model: "deepseek-flash",
    steps: [],
    progress: { status: "completed", current_event_id: "", completed_events: 0, phase_label: "" },
    artifacts: [],
    attachments: [],
    images: [],
    cua: null,
    job_id: "",
    kind: "chat",
    extra: {},
  };
}

describe("unified assistant Bubble (WorkBubble)", () => {
  it("renders iteration bubble: flow header, folded trace, result and artifacts", async () => {
    const user = userEvent.setup();
    render(<WorkBubble bubble={iteration} onRetry={vi.fn()} />);

    expect(document.querySelector(".work-result")?.textContent).toBeTruthy();
    expect(screen.getByText("交付产物")).toBeInTheDocument();
    // finished history starts folded; the trace is behind the toggle
    expect(screen.queryByText("过程轨迹")).toBeNull();
    const header = screen.getByRole("button", { name: /工作 已完成/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector('[data-flow="iteration"]')).toBeTruthy();

    await user.click(header);
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
    const trace = document.querySelector(".work-trace");
    const result = document.querySelector(".work-result-block");
    const artifacts = document.querySelector(".work-artifacts");
    expect(trace && result && artifacts).toBeTruthy();
    expect(trace!.compareDocumentPosition(result!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(result!.compareDocumentPosition(artifacts!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("renders direct / legacy-no-extra as the same Bubble without 工作已完成 header", () => {
    render(<WorkBubble bubble={legacyDirect()} onRetry={vi.fn()} />);
    expect(screen.getByText("你好，这是一个直接回复。")).toBeInTheDocument();
    expect(screen.queryByText(/工作已完成/)).toBeNull();
    expect(screen.queryByText(/工作 已完成/)).toBeNull();
    expect(document.querySelector('[data-flow="direct"]')).toBeTruthy();
    expect(screen.getByRole("button", { name: /对话/ })).toBeInTheDocument();
    expect(screen.getByText("deepseek-flash")).toBeInTheDocument();
  });

  it("renders CUA as the same Bubble: approvals/actions/screenshots inside it", () => {
    render(<WorkBubble bubble={cuaDone} onRetry={vi.fn()} />);
    expect(document.querySelector('[data-flow="computer_use"]')).toBeTruthy();
    expect(screen.getByRole("button", { name: /电脑操作 已完成/ })).toBeInTheDocument();
    expect(screen.getByText("操作记录")).toBeInTheDocument();
    expect(screen.getByText(/2 条动作/)).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "桌面 截图" })).toBeInTheDocument();
    expect(document.querySelector(".bubble-image-grid img")).toBeTruthy();
  });

  it("renders guard flow with 安全边界 label", () => {
    render(<WorkBubble bubble={guard} onRetry={vi.fn()} />);
    expect(document.querySelector('[data-flow="guard"]')).toBeTruthy();
    expect(screen.getByRole("button", { name: /安全边界/ })).toBeInTheDocument();
    expect(screen.queryByText("过程轨迹")).toBeNull();
  });

  it("degrades gracefully when the historical job is missing", () => {
    render(<WorkBubble bubble={missingJob} onRetry={vi.fn()} />);
    expect(document.querySelector('[data-flow="iteration"]')).toBeTruthy();
    expect(screen.getByText(/历史消息/)).toBeInTheDocument();
  });

  it("normalizes only messages[].bubble and ignores legacy fields", () => {
    const item = normalizeMessage(
      {
        id: "legacy-id",
        role: "assistant",
        text: "OLD LEGACY TEXT",
        bubble: legacyDirect(),
      } as never,
      0,
    );
    expect(item.final_text).toBe("你好，这是一个直接回复。");
    expect(item.message_id).toBe("msg_legacy_direct");
    const missing = normalizeMessage({ id: "no-bubble", role: "assistant", text: "OLD" } as never, 1);
    expect(missing.final_text).toBe("");
    expect(missing.flow_type).toBe("direct");
  });
});
