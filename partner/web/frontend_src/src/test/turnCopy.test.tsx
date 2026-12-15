import { describe, expect, it } from "vitest";
import { bubbleCopyText, cleanBubbleText, normalizeConversation } from "../lib/turn";
import type { BubbleView } from "../lib/turn";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];

describe("bubbleCopyText / cleanBubbleText", () => {
  it("copies cleaned final text without status header or artifact appendix", () => {
    const bubble: BubbleView = {
      ...bubbles[1],
      final_text:
        "工作已完成（用时 1 分）\n\n三条要点：一是 X；二是 Y。\n\n产物：\n- [报告.md](/api/artifacts/a/download)\n",
    };
    const text = bubbleCopyText(bubble);
    expect(text).toContain("三条要点");
    expect(text).not.toContain("工作已完成");
    expect(text).not.toContain("报告.md");
    expect(text).not.toContain("产物：");
  });

  it("strips the direct status header but keeps an honest no-artifact notice", () => {
    expect(cleanBubbleText("工作已完成（用时 2 秒）\n\n你好")).toBe("你好");
    expect(cleanBubbleText("这次没有产出。\n本次运行没有登记产物。", [])).toContain("本次运行没有登记产物。");
    expect(cleanBubbleText("【产出】已生成数据文件\n本次运行没有登记产物。", [])).not.toContain("本次运行没有登记产物。");
  });

  it("never cleans user text when copying", () => {
    const userBubble: BubbleView = { ...bubbles[0], role: "user", final_text: "工作已完成（引用）这是用户原文" };
    expect(bubbleCopyText(userBubble)).toBe("工作已完成（引用）这是用户原文");
  });

  it("normalizes only messages[].bubble, not legacy compatible fields", () => {
    const items = normalizeConversation({
      messages: [
        { message_id: "m1", role: "user", text: "LEGACY", bubble: bubbles[4] },
        { message_id: "m2", role: "assistant", text: "LEGACY WORK", bubble: bubbles[2] },
      ],
    });
    expect(items[0].attachments).toHaveLength(1);
    expect(items[0].attachments[0].is_image).toBe(true);
    expect(items[1].flow_type).toBe("computer_use");
    expect(items[1].cua?.actions).toHaveLength(2);
    expect(items[1].images).toHaveLength(1);
    expect(items[1].final_text).not.toBe("LEGACY WORK");
  });
});
