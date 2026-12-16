import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AppTopBar } from "../components/AppTopBar";

const postMessage = vi.fn();

beforeEach(() => {
  postMessage.mockClear();
  delete window.__PARTNER_APP__;
  delete window.chrome;
});

afterEach(() => {
  cleanup();
  delete window.__PARTNER_APP__;
  delete window.chrome;
});

function renderBar(onHome = vi.fn(), onOpenSidebar = vi.fn()) {
  return render(<AppTopBar onHome={onHome} onOpenSidebar={onOpenSidebar} />);
}

describe("AppTopBar (fixed shell topbar)", () => {
  it("shows brand Partner + theme/font only; no page subtitle, protocol chip, nav or 新对话", () => {
    renderBar();
    expect(screen.getByRole("link", { name: "Partner" })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: "Partner" })).toHaveTextContent("Partner");
    expect(screen.getByRole("group", { name: "界面主题色" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "界面字号" })).toBeInTheDocument();
    expect(screen.queryByText("协议 v1")).toBeNull();
    expect(screen.queryByRole("link", { name: "改进" })).toBeNull();
    expect(screen.queryByRole("link", { name: "系统" })).toBeNull();
    expect(screen.queryByRole("button", { name: /新对话/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /进化/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /协议评审/ })).toBeNull();
    expect(screen.queryByText("对话")).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("calls onHome on brand click and onOpenSidebar on the narrow menu button", () => {
    const onHome = vi.fn();
    const onOpenSidebar = vi.fn();
    renderBar(onHome, onOpenSidebar);
    fireEvent.click(screen.getByRole("link", { name: "Partner" }));
    expect(onHome).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "打开导航" }));
    expect(onOpenSidebar).toHaveBeenCalledTimes(1);
  });

  it("shows 最小化/最大化/关闭 controls in PartnerApp and posts window actions", () => {
    window.__PARTNER_APP__ = true;
    window.chrome = { webview: { postMessage } };
    renderBar();
    expect(screen.getByRole("group", { name: "窗口控制" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "最小化" }));
    expect(postMessage).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "partner-window", action: "minimize" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "最大化" }));
    expect(postMessage).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "partner-window", action: "maximize" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(postMessage).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "partner-window", action: "close" }),
    );
  });

  it("drags from blank titlebar and double-clicks blank titlebar to toggle maximize", () => {
    window.__PARTNER_APP__ = true;
    window.chrome = { webview: { postMessage } };
    renderBar();
    const bar = screen.getByRole("banner");
    fireEvent.mouseDown(bar, { button: 0 });
    expect(postMessage).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "partner-window", action: "drag" }),
    );
    fireEvent.doubleClick(bar);
    expect(postMessage).toHaveBeenLastCalledWith(
      JSON.stringify({ type: "partner-window", action: "maximize" }),
    );
    postMessage.mockClear();
    fireEvent.mouseDown(screen.getByRole("link", { name: "Partner" }), { button: 0 });
    expect(postMessage).not.toHaveBeenCalled();
  });

  it("hides window controls and drag handlers outside PartnerApp", () => {
    renderBar();
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull();
    expect(screen.queryByTestId("win-controls")).toBeNull();
    expect(screen.queryByRole("group", { name: "窗口控制" })).toBeNull();
    fireEvent.mouseDown(screen.getByRole("banner"), { button: 0 });
    expect(postMessage).not.toHaveBeenCalled();
  });
});
