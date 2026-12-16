import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

vi.mock("../lib/api", () => ({
  api: {
    improveSystem: vi.fn(async () => ({ protocol_version: 1, approved_rules: ["artifact_policy"] })),
  },
}));

import { AppTopBar } from "../components/AppTopBar";

function renderBar() {
  return render(<AppTopBar onNewChat={vi.fn()} onOpenSidebar={vi.fn()} />);
}

describe("AppTopBar (unified DSH titlebar)", () => {
  it("shows the shared 对话/改进/系统 nav links and 新对话", async () => {
    renderBar();
    await screen.findByText("协议 v1");
    expect(screen.getByRole("link", { name: "对话" })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: "改进" })).toHaveAttribute("href", "/improve");
    expect(screen.getByRole("link", { name: "系统" })).toHaveAttribute("href", "/system");
    expect(screen.getByRole("link", { name: "对话" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("button", { name: /新对话/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Partner 对话" })).toHaveAttribute("href", "/");
  });

  it("removes the old 进化 / 协议评审 / 系统 buttons", async () => {
    renderBar();
    await screen.findByText("协议 v1");
    expect(screen.queryByRole("button", { name: /进化/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /协议评审/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /系统/ })).toBeNull();
    expect(screen.queryByText("协议评审")).toBeNull();
  });

  it("renders the protocol chip from /api/improve/system and has no backend/model selector", async () => {
    renderBar();
    expect(await screen.findByText("协议 v1")).toBeInTheDocument();
    expect(screen.queryByText("CPU-3 · 服务器")).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByText(/本机管理员/)).toBeNull();
  });
});
