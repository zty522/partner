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

describe("Shell v3 (fixed sidebar 新对话/待办/改进/对话记录/系统 + 3 improve tabs)", () => {
  it("renders the compact sidebar order and no old six-category nav", async () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const text = sidebar.textContent || "";
    const order = ["新对话", "待办", "子 Agent", "底座", "改进", "对话记录", "系统"];
    let last = -1;
    for (const label of order) {
      const idx = text.indexOf(label);
      expect(idx, label).toBeGreaterThan(last);
      last = idx;
    }
    expect(within(sidebar).getByTestId("new-chat")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("nav-todo")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("nav-agents")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("nav-bases")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("nav-improve")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("nav-system")).toBeInTheDocument();
    for (const gone of ["改进项", "检查项", "实验", "历史", "自进化"]) {
      expect(within(sidebar).queryByText(gone)).toBeNull();
    }
    expect(within(sidebar).getByText("对话记录")).toBeInTheDocument();
    expect(within(sidebar).getByText("规则版本")).toBeInTheDocument(); // display mapping: stored title keeps 协议版本, UI shows 规则版本
    expect(within(sidebar).getByText("桌面文件")).toBeInTheDocument();
    expect(within(sidebar).getByText("运行中")).toBeInTheDocument();
    expect(within(sidebar).getByText("加载更多（剩余 2）")).toBeInTheDocument();
    await waitFor(() => expect(within(sidebar).getByText("后端在线")).toBeInTheDocument());
    expect(within(sidebar).getByText("CPU-3 · 服务器")).toBeInTheDocument();
    // old topbar items stay gone
    const topbar = screen.getByRole("banner");
    expect(within(topbar).queryByRole("link", { name: "改进" })).toBeNull();
    expect(within(topbar).queryByRole("button", { name: /新对话/ })).toBeNull();
    expect(within(topbar).queryByText(/协议 v/)).toBeNull();
    expect(screen.getByRole("link", { name: "Partner" })).toHaveTextContent("Partner");
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "none" });
    expect(screen.queryByTestId("improve-tabs")).toBeNull();
    expect(document.title).toBe("Partner · 对话");
  });

  it("待办 and 改进 share the embed iframe; 改进 shows 3 tabs; switching never reloads", () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const chatMain = screen.getByTestId("chat-main");
    const improvePane = screen.getByTestId("view-improve");
    const iframe = screen.getByTitle("改进");
    const iframeSrc = iframe.getAttribute("src");

    fireEvent.click(screen.getByTestId("nav-todo"));
    expect(window.location.pathname).toBe("/todo");
    expect(document.title).toBe("Partner · 待办");
    expect(screen.getByTestId("nav-todo")).toHaveAttribute("aria-current", "page");
    expect(improvePane).toHaveStyle({ display: "flex" });
    expect(improvePane).toHaveAttribute("data-mode", "todo");
    expect(screen.queryByTestId("improve-tabs")).toBeNull();
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "none" });
    expect(screen.getByTestId("chat-main")).toBe(chatMain);
    expect(screen.getByLabelText("主导航")).toBe(sidebar);

    fireEvent.click(screen.getByTestId("nav-improve"));
    expect(window.location.pathname).toBe("/improve");
    expect(document.title).toBe("Partner · 改进");
    expect(improvePane).toHaveAttribute("data-mode", "improve");
    expect(screen.getByTestId("improve-tabs")).toBeInTheDocument();
    expect(screen.getByTestId("improve-tab-items")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("improve-tab-checks")).toBeInTheDocument();
    expect(screen.getByTestId("improve-tab-evolution")).toBeInTheDocument();
    // same iframe node + same src: view switches via postMessage, no reload
    expect(screen.getByTitle("改进")).toBe(iframe);
    expect(screen.getByTitle("改进")).toHaveAttribute("src", iframeSrc);
    expect(screen.getByTestId("chat-main")).toBe(chatMain);

    fireEvent.click(screen.getByTestId("improve-tab-checks"));
    expect(window.location.pathname).toBe("/improve/checks");
    expect(screen.getByTestId("improve-tab-checks")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("improve-tab-items")).toHaveAttribute("aria-selected", "false");
    expect(screen.getByTitle("改进")).toBe(iframe);

    fireEvent.click(screen.getByTestId("improve-tab-evolution"));
    expect(window.location.pathname).toBe("/improve/evolution");
    expect(screen.getByTestId("improve-tab-evolution")).toHaveAttribute("aria-selected", "true");
    expect(document.title).toBe("Partner · 改进");
    expect(screen.getByLabelText("主导航")).toBe(sidebar);
  });

  it("系统 opens its own embed pane and chat remains mounted", () => {
    renderShell();
    const chatMain = screen.getByTestId("chat-main");
    fireEvent.click(screen.getByTestId("nav-improve"));
    fireEvent.click(screen.getByTestId("nav-system"));
    expect(window.location.pathname).toBe("/system");
    expect(document.title).toBe("Partner · 系统");
    expect(screen.getByTestId("view-system")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("view-improve")).toHaveStyle({ display: "none" });
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "none" });
    expect(screen.getByTitle("系统")).toHaveAttribute("src", "/embed/system?embed=1");
    expect(screen.getByTestId("chat-main")).toBe(chatMain);
  });

  it("new chat / conversation click / rename / load more call Chat and switch to chat", () => {
    renderShell();
    fireEvent.click(screen.getByTestId("nav-todo"));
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

  it("restores views from direct URL / legacy deep links and handles popstate", async () => {
    window.history.replaceState({}, "", "/improve/evolution");
    renderShell();
    expect(screen.getByTestId("improve-tab-evolution")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("view-improve")).toHaveAttribute("data-mode", "improve");
    expect(screen.getByTitle("改进")).toHaveAttribute("src", "/embed/improve?embed=1&view=evolution");

    window.history.pushState({}, "", "/system");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-system")).toHaveStyle({ display: "flex" }));
    expect(screen.getByTestId("nav-system")).toHaveAttribute("aria-current", "page");

    window.history.pushState({}, "", "/improve/checks");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("improve-tab-checks")).toHaveAttribute("aria-selected", "true"));

    window.history.pushState({}, "", "/todo");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-improve")).toHaveAttribute("data-mode", "todo"));
    expect(screen.getByTestId("nav-todo")).toHaveAttribute("aria-current", "page");

    window.history.pushState({}, "", "/");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" }));
  });

  it("maps legacy /improve/<view> links: todo→待办, history/experiments→实验", async () => {
    window.history.replaceState({}, "", "/improve/todo");
    const first = renderShell();
    expect(screen.getByTestId("nav-todo")).toHaveAttribute("aria-current", "page");
    expect(screen.getByTestId("view-improve")).toHaveAttribute("data-mode", "todo");
    first.unmount();

    window.history.replaceState({}, "", "/improve/history");
    const second = renderShell();
    expect(screen.getByTestId("improve-tab-evolution")).toHaveAttribute("aria-selected", "true");
    second.unmount();

    window.history.replaceState({}, "", "/improve/experiments");
    renderShell();
    expect(screen.getByTestId("improve-tab-evolution")).toHaveAttribute("aria-selected", "true");
  });

  it("mirrors an embed-internal view change (e.g. 去检查项) into the shell tab/URL", async () => {
    renderShell();
    const iframe = screen.getByTitle("改进") as HTMLIFrameElement;
    fireEvent.click(screen.getByTestId("nav-todo"));
    window.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "partner-improve", event: "state", view: "checks", counts: { todo: 68, items: 64, checks: 8, evolution: 0 } },
        source: iframe.contentWindow,
      }),
    );
    await waitFor(() => expect(window.location.pathname).toBe("/improve/checks"));
    expect(screen.getByTestId("improve-tab-checks")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("view-improve")).toHaveAttribute("data-mode", "improve");
  });

  it("updates sidebar 待办 badge from the improve iframe counts message", async () => {
    renderShell();
    const iframe = screen.getByTitle("改进") as HTMLIFrameElement;
    const counts = { todo: 69, items: 64, checks: 8, experiments: 0, history: 80, evolution: 0 };
    window.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "partner-improve", event: "state", view: "todo", counts },
        source: iframe.contentWindow,
      }),
    );
    await waitFor(() =>
      expect(within(screen.getByTestId("nav-todo")).getByText("69")).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByTestId("nav-improve"));
    await waitFor(() => expect(screen.getByTestId("improve-tab-items")).toHaveTextContent("64"));
    expect(screen.getByTestId("improve-tab-checks")).toHaveTextContent("8");
    expect(screen.getByTestId("improve-tab-evolution")).toHaveTextContent("0");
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
