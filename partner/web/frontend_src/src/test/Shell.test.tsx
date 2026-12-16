import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  chatActions: {
    newChat: vi.fn(),
    open: vi.fn(),
    rename: vi.fn(),
    loadMore: vi.fn(),
    retry: vi.fn(),
  },
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      healthz: vi.fn(async () => ({ ok: true })),
    },
  };
});

vi.mock("../pages/Chat", async () => {
  const React = await import("react");
  const { useShellBridge } = await import("../lib/chatBridge");
  const conversations = [
    { conversation_id: "c1", title: "协议版本", status: "done", last_activity_at: "2026-12-16T09:31:00", updated_at: "2026-12-16T09:31:00" },
    { conversation_id: "c2", title: "桌面文件", status: "running", last_activity_at: "2026-12-16T09:20:00", updated_at: "2026-12-16T09:20:00" },
    { conversation_id: "c3", title: "整理报告", status: "done", last_activity_at: "2026-12-16T09:10:00", updated_at: "2026-12-16T09:10:00" },
  ];
  function Chat() {
    const bridge = useShellBridge();
    React.useEffect(() => {
      bridge?.register(
        { conversations, total: 5, hasMore: true, loadingMore: false, error: "", activeId: "c1" },
        mocks.chatActions,
      );
    }, [bridge]);
    return React.createElement("div", { "data-testid": "chat-main" }, "chat-main");
  }
  return { Chat };
});

import { Shell } from "../components/Shell";

const backend = { label: "CPU-3 · 服务器", kind: "host", hostname: "CPU-3", os: "Linux", address: "", python: "3.10" };

function renderShell() {
  return render(<Shell csrf="csrf-test" backend={backend} />);
}

beforeEach(() => {
  window.history.replaceState({}, "", "/");
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
});

describe("Shell (fixed sidebar + switchable main, DSH-style)", () => {
  it("renders the topbar without nav/new-chat/protocol and the sidebar in the required order", async () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const text = sidebar.textContent || "";
    const order = ["新对话", "待办", "改进项", "检查项", "实验", "历史", "自进化", "对话记录", "系统"];
    let last = -1;
    for (const label of order) {
      const idx = text.indexOf(label);
      expect(idx, label).toBeGreaterThan(last);
      last = idx;
    }
    expect(within(sidebar).getByTestId("new-chat")).toBeInTheDocument();
    for (const id of ["todo", "items", "checks", "experiments", "history", "evolution"]) {
      expect(within(sidebar).getByTestId(`nav-${id}`)).toBeInTheDocument();
    }
    expect(within(sidebar).getByTestId("nav-system")).toBeInTheDocument();
    expect(within(sidebar).getByText("对话记录")).toBeInTheDocument();
    expect(within(sidebar).getByText("协议版本")).toBeInTheDocument();
    expect(within(sidebar).getByText("桌面文件")).toBeInTheDocument();
    expect(within(sidebar).getByText("运行中")).toBeInTheDocument();
    expect(within(sidebar).getByText("加载更多（剩余 2）")).toBeInTheDocument();
    await waitFor(() => expect(within(sidebar).getByText("后端在线")).toBeInTheDocument());
    expect(within(sidebar).getByText("CPU-3 · 服务器")).toBeInTheDocument();
    // old topbar items are gone (sidebar owns the same labels)
    const topbar = screen.getByRole("banner");
    expect(within(topbar).queryByRole("link", { name: "改进" })).toBeNull();
    expect(within(topbar).queryByRole("link", { name: "系统" })).toBeNull();
    expect(within(topbar).queryByRole("button", { name: /新对话/ })).toBeNull();
    expect(within(topbar).queryByText(/协议 v/)).toBeNull();
    expect(within(topbar).getByRole("link", { name: "Partner" })).toHaveTextContent("Partner");
    // default view = chat
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "none" });
  });

  it("switches only the right main area, keeps sidebar/chat mounted and syncs the URL", () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const chatMain = screen.getByTestId("chat-main");
    const chatPane = screen.getByTestId("view-chat");
    const improvePane = screen.getByTestId("view-improve");

    fireEvent.click(screen.getByTestId("nav-checks"));
    expect(window.location.pathname).toBe("/improve/checks");
    expect(document.title).toBe("Partner · 改进");
    expect(screen.getByTestId("nav-checks")).toHaveAttribute("aria-current", "page");
    expect(improvePane).toHaveStyle({ display: "flex" });
    expect(chatPane).toHaveStyle({ display: "none" });
    // sidebar + chat component are the same DOM nodes (no full reload/remount)
    expect(screen.getByLabelText("主导航")).toBe(sidebar);
    expect(screen.getByTestId("chat-main")).toBe(chatMain);
    expect(screen.getByTitle("改进")).toHaveAttribute("src", "/embed/improve?embed=1&view=todo");

    fireEvent.click(screen.getByTestId("nav-items"));
    expect(window.location.pathname).toBe("/improve/items");
    expect(screen.getByTestId("nav-items")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("nav-checks")).not.toHaveAttribute("aria-current");

    fireEvent.click(screen.getByTestId("nav-system"));
    expect(window.location.pathname).toBe("/system");
    expect(document.title).toBe("Partner · 系统");
    expect(screen.getByTestId("view-system")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "none" });
    expect(screen.getByTitle("系统")).toHaveAttribute("src", "/embed/system?embed=1");
    expect(screen.getByTestId("chat-main")).toBe(chatMain);

    fireEvent.click(screen.getByTestId("nav-todo"));
    expect(window.location.pathname).toBe("/improve");
    expect(document.title).toBe("Partner · 改进");
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("view-system")).toHaveStyle({ display: "none" });
  });

  it("new chat / conversation click / rename / load more call Chat and switch to chat", () => {
    renderShell();
    fireEvent.click(screen.getByTestId("nav-todo"));
    expect(window.location.pathname).toBe("/improve");
    fireEvent.click(screen.getByTestId("new-chat"));
    expect(mocks.chatActions.newChat).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe("/");
    expect(document.title).toBe("Partner · 对话");
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });

    fireEvent.click(screen.getByText("桌面文件"));
    expect(mocks.chatActions.open).toHaveBeenCalledWith("c2");
    expect(window.location.pathname).toBe("/");

    fireEvent.click(screen.getAllByRole("button", { name: "重命名对话" })[0]);
    expect(mocks.chatActions.rename).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText("加载更多（剩余 2）"));
    expect(mocks.chatActions.loadMore).toHaveBeenCalledTimes(1);
  });

  it("restores the view from direct URL / refresh and handles popstate (back/forward)", async () => {
    window.history.replaceState({}, "", "/improve/evolution");
    renderShell();
    expect(screen.getByTestId("nav-evolution")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "flex" });
    expect(screen.getByTitle("改进")).toHaveAttribute("src", "/embed/improve?embed=1&view=evolution");

    window.history.pushState({}, "", "/system");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-system")).toHaveStyle({ display: "flex" }));
    expect(screen.getByTestId("nav-system")).toHaveAttribute("aria-current", "page");

    window.history.pushState({}, "", "/improve/items");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("nav-items")).toHaveAttribute("aria-current", "page"));
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "flex" });

    window.history.pushState({}, "", "/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" }));
  });

  it("opens the narrow-screen sidebar drawer via ☰ and closes it from the backdrop", () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    expect(sidebar).not.toHaveClass("open");
    fireEvent.click(screen.getByRole("button", { name: "打开导航" }));
    expect(sidebar).toHaveClass("open");
    fireEvent.click(screen.getByRole("button", { name: "关闭导航" }));
    expect(sidebar).not.toHaveClass("open");
  });
});
