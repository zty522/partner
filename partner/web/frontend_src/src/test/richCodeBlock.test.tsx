import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { RichText } from "../lib/rich";

describe("RichText fenced code blocks", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
  });

  it("renders a language label and copies only the code body", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    render(<RichText text={"```python\nprint('hi')\n  x = 1\n```"} />);
    expect(screen.getByText("python")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "复制代码" }));
    expect(writeText).toHaveBeenCalledWith("print('hi')\n  x = 1");
    await waitFor(() => expect(screen.getByRole("button", { name: "已复制" })).toBeInTheDocument());
  });

  it("uses text label when language is missing", () => {
    render(<RichText text={"```\nplain\n```"} />);
    expect(screen.getByText("text")).toBeInTheDocument();
  });

  it("keeps long code inside a scrollable pre without truncating", () => {
    const long = "x".repeat(200);
    render(<RichText text={"```js\n" + long + "\n```"} />);
    const pre = document.querySelector(".rich-code-block pre.rich-pre");
    expect(pre).toBeTruthy();
    expect(pre!.querySelector("code")!.textContent).toBe(long);
    expect(document.querySelector(".rich-code-block")).toBeTruthy();
  });
});
