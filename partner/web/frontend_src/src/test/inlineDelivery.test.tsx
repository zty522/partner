import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { RichText } from "../lib/rich";

describe("inline delivery", () => {
  it("keeps code and tables separate and copies only the selected code", async () => {
    const user = userEvent.setup();
    const body = "def down(n):\n    return down(n - 1) if n else 0";
    render(<RichText text={`说明\n\n\`\`\`js\nfoo()\n\`\`\`\n\n\`\`\`python\n${body}\n\`\`\`\n\n| n | 结果 |\n| --- | --- |\n| 1 | 0 |`} />);
    expect(screen.getByRole("table")).toBeInTheDocument();
    const block = screen.getByText("python").closest(".rich-code-block") as HTMLElement;
    expect(block.querySelector("code")?.textContent).toBe(body);
    await user.click(within(block).getByRole("button", {name: "复制代码"}));
    expect(await navigator.clipboard.readText()).toBe(body);
  });
});
