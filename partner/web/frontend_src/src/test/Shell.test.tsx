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

const GONE_NAV_TESTIDS = ["nav-todo", "nav-agents", "nav-bases", "nav-improve", "nav-system"];
const GONE_PANES = ["view-bases", "view-agents", "view-improve", "view-system"];
const GONE_SIDEBAR_LABELS = ["待办", "子 Agent", "底座", "改进", "系统", "改进项", "检查项", "实验", "历史", "自进化"];

beforeEach(() => {
  window.history.replaceState({}, "", "/");
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  window.history.replaceState({}, "", "/");
});

describe("Shell (只对话: sidebar 新对话 + 对话记录 + status, chat-only main)", () => {
  it("renders only conversation entries in the sidebar — no old nav items or pages", async () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const text = sidebar.textContent || "";
    // order: 新对话 before 对话记录
    const newChatIdx = text.indexOf("新对话");
    const convIdx = text.indexOf("对话记录");
    expect(newChatIdx).toBeGreaterThanOrEqual(0);
    expect(convIdx).toBeGreaterThan(newChatIdx);
    expect(within(sidebar).getByTestId("new-chat")).toBeInTheDocument();
    for (const testId of GONE_NAV_TESTIDS) {
      expect(within(sidebar).queryByTestId(testId)).toBeNull();
      expect(screen.queryByTestId(testId)).toBeNull();
    }
    for (const label of GONE_SIDEBAR_LABELS) {
      expect(within(sidebar).queryByText(label)).toBeNull();
    }
    // no nav landmark inside the sidebar any more
    expect(within(sidebar).queryByRole("navigation")).toBeNull();
    expect(within(sidebar).getByText("对话记录")).toBeInTheDocument();
    expect(within(sidebar).getByText("规则版本")).toBeInTheDocument(); // display mapping: stored title keeps 协议版本, UI shows 规则版本
    expect(within(sidebar).getByText("桌面文件")).toBeInTheDocument();
    expect(within(sidebar).getByText("运行中")).toBeInTheDocument();
    expect(within(sidebar).getByText("加载更多（剩余 2）")).toBeInTheDocument();
    await waitFor(() => expect(within(sidebar).getByText("后端在线")).toBeInTheDocument());
    expect(within(sidebar).getByText("CPU-3 · 服务器")).toBeInTheDocument();

    // main area is chat only: no 改进/系统/底座/子 Agent panes, iframes or tabs
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.getByTestId("chat-main")).toBeInTheDocument();
    for (const testId of GONE_PANES) {
      expect(screen.queryByTestId(testId)).toBeNull();
    }
    expect(screen.queryByTestId("improve-tabs")).toBeNull();
    expect(screen.queryByTitle("改进")).toBeNull();
    expect(screen.queryByTitle("系统")).toBeNull();
    expect(document.querySelectorAll("iframe")).toHaveLength(0);

    // topbar items stay gone
    const topbar = screen.getByRole("banner");
    expect(within(topbar).queryByRole("link", { name: "改进" })).toBeNull();
    expect(within(topbar).queryByRole("button", { name: /新对话/ })).toBeNull();
    expect(within(topbar).queryByText(/协议 v/)).toBeNull();
    expect(screen.getByRole("link", { name: "Partner" })).toHaveTextContent("Partner");
    expect(document.title).toBe("Partner · 对话");
  });

  it("new chat / conversation click / rename / load more call Chat and stay on the conversation view", () => {
    renderShell();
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
    expect(window.location.pathname).toBe("/");
  });

  it("normalizes legacy deep links (/improve, /todo, /system, /bases, /agents) to the conversation view", () => {
    for (const legacy of ["/improve", "/improve/evolution", "/improve/checks", "/todo", "/system", "/bases", "/agents"]) {
      window.history.replaceState({}, "", legacy);
      const rendered = renderShell();
      expect(window.location.pathname, legacy).toBe("/");
      expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
      for (const testId of GONE_PANES) {
        expect(screen.queryByTestId(testId), legacy).toBeNull();
      }
      expect(document.querySelectorAll("iframe")).toHaveLength(0);
      expect(screen.getByTestId("new-chat")).toBeInTheDocument();
      expect(document.title).toBe("Partner · 对话");
      rendered.unmount();
    }
  });

  it("ignores popstate back to legacy paths and keeps the conversation view", async () => {
    renderShell();
    window.history.pushState({}, "", "/improve/checks");
    window.dispatchEvent(new PopStateEvent("popstate"));
    await waitFor(() => expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" }));
    for (const testId of GONE_PANES) {
      expect(screen.queryByTestId(testId)).toBeNull();
    }
    expect(screen.queryByTestId("improve-tabs")).toBeNull();
    expect(document.title).toBe("Partner · 对话");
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
