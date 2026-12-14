import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WorkBubble } from "../components/WorkBubble";
import type { ChatItem } from "../lib/turn";

function item(): ChatItem {
  return {
    key: "k1",
    id: "job_1",
    role: "assistant",
    text: "工作已完成（用时 1 分）\n\n三条要点：一是 X；二是 Y；三是 Z。",
    ts: "2026-12-10T12:00:00+08:00",
    status: "completed",
    kind: "work",
    model: "deepseek-flash",
    work: {
      job_id: "job_1",
      model: "deepseek-flash",
      elapsed_seconds: 60,
      steps: [
        { status: "completed", label: "检索", detail: "step one" },
        { status: "completed", label: "核验", detail: "step two" },
      ],
      artifacts: [
        { artifact_id: "a1", name: "调研结论.md", kind: "report_markdown",
          size_bytes: 120, download_url: "/api/artifacts/a1/download" },
      ],
      progress: null,
      state: "completed",
      current_event: "",
      completed_events: 2,
    },
  };
}

describe("WorkBubble", () => {
  it("keeps the result and artifacts visible while the trace is folded", async () => {
    const user = userEvent.setup();
    render(<WorkBubble item={item()} onRetry={vi.fn()} />);

    // result is visible without expanding the trace
    expect(screen.getByText(/三条要点/)).toBeInTheDocument();
    expect(screen.getByText("交付产物")).toBeInTheDocument();
    expect(screen.getByText("调研结论.md")).toBeInTheDocument();
    // finished history starts folded; the trace is behind the toggle
    expect(screen.queryByText("过程轨迹")).toBeNull();
    expect(screen.getByRole("button", { name: /工作 · 已完成/ })).toHaveAttribute(
      "aria-expanded", "false",
    );

    await user.click(screen.getByRole("button", { name: /工作 · 已完成/ }));
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
    expect(screen.getByText("检索")).toBeInTheDocument();
    expect(screen.getByText("核验")).toBeInTheDocument();
    // Order: status header -> folded trace -> answer -> artifacts.  The trace
    // is collapsed by default but its slot is before the main content.
    const trace = document.querySelector(".work-trace");
    const result = document.querySelector(".work-result-block");
    const artifacts = document.querySelector(".work-artifacts");
    expect(trace && result && artifacts).toBeTruthy();
    expect(trace!.compareDocumentPosition(result!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(result!.compareDocumentPosition(artifacts!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
