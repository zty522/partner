import { describe, expect, it } from "vitest";
import { bubbleCopyText } from "../lib/turn";
import type { ChatItem } from "../lib/turn";

function workItem(): ChatItem {
  return {
    key: "k", id: "m", role: "assistant", text: "完整原始文本（含内部事件）",
    ts: "", status: "done", kind: "work", model: "m",
    work: {
      job_id: "job_1", model: "m", elapsed_seconds: 1,
      steps: [{ ts: "", label: "执行", detail: "delivery.send_text", status: "ok" }],
      artifacts: [{ artifact_id: "a", name: "报告.md", kind: "report_markdown",
                    size_bytes: 1, download_url: "/x" }],
      progress: null, state: "completed", current_event: "", completed_events: 1,
      presentation: {
        answer: "主要结论", findings: "要点一", sources: [{ url: "https://x", title: "论文",
          snippet: "", published: "" }], artifacts: [],
        execution: { sources: 1, artifacts: 0, events: 1, failed_steps: 0, verified: true },
        contextBlocks: [],
      },
    },
  };
}

describe("bubbleCopyText", () => {
  it("copies answer/findings/sources but not trace or artifact appendix", () => {
    const text = bubbleCopyText(workItem());
    expect(text).toContain("主要结论");
    expect(text).toContain("要点一");
    expect(text).toContain("https://x");
    expect(text).not.toContain("delivery.send_text");
    expect(text).not.toContain("报告.md");
    expect(text).not.toContain("完整原始文本");
  });
});
