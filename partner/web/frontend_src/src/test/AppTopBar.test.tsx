import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AppTopBar } from "../components/AppTopBar";

describe("AppTopBar", () => {
  it("shows the system entry and no duplicate backend label", () => {
    render(
      <AppTopBar
        onNewChat={vi.fn()}
        onOpenSidebar={vi.fn()}
        onOpenSystem={vi.fn()}
        onOpenEvolution={vi.fn()}
      />,
    );
    expect(screen.queryByText("CPU-3 · 服务器")).toBeNull();
    expect(screen.getByRole("button", { name: /系统/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /新对话/ })).toBeInTheDocument();
  });

  it("has no model selector in the top bar (model lives in the composer)", () => {
    render(
      <AppTopBar
        onNewChat={vi.fn()}
        onOpenSidebar={vi.fn()}
        onOpenSystem={vi.fn()}
        onOpenEvolution={vi.fn()}
      />,
    );
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(/本机管理员/)).toBeNull();
  });
});
