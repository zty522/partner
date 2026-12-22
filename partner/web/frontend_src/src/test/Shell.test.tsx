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
      apiConfig: vi.fn(async () => ({
        default_provider: "deepseek",
        providers: [
          {
            name: "deepseek",
            base_url: "https://api.example/v1",
            model: "deepseek-chat",
            api_key_configured: true,
          },
        ],
      })),
      settingsOverview: vi.fn(async () => ({
        ok: true,
        version: "1.3.98",
        platform: { os: "Linux", release: "6.8", python: "3.10.12" },
        install_dir: "/opt/partner",
        workspace: "/home/user/partner-workspace",
        desktop_home: "",
        conversations: { path: "/home/user/partner-workspace/conversations", count: 3, bytes: 2048 },
        api_config: { path: "/home/user/partner-workspace/config/api.json", present: true },
      })),
      remoteStatus: vi.fn(async () => ({
        ok: true,
        remote: { state: "unconfigured", configured: false },
      })),
      openSettingsFolder: vi.fn(async () => ({
        ok: true,
        opened: true,
        path: "/home/user/partner-workspace",
      })),
      remoteConnect: vi.fn(async () => ({
        ok: true,
        remote: { state: "connected", configured: true, label: "lab", base_url: "http://127.0.0.1:8766" },
      })),
      remoteDisconnect: vi.fn(async () => ({
        ok: true,
        remote: { state: "disconnected", configured: true },
      })),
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

describe("Shell (只对话: sidebar 新对话 + 对话记录 + 设置, chat-first main)", () => {
  it("renders only conversation entries in the sidebar and 设置 at the bottom — no old nav items or backend label", async () => {
    renderShell();
    const sidebar = screen.getByLabelText("主导航");
    const text = sidebar.textContent || "";
    // order: 新对话 before 对话记录 before 设置
    const newChatIdx = text.indexOf("新对话");
    const convIdx = text.indexOf("对话记录");
    const settingsIdx = text.indexOf("设置");
    expect(newChatIdx).toBeGreaterThanOrEqual(0);
    expect(convIdx).toBeGreaterThan(newChatIdx);
    expect(settingsIdx).toBeGreaterThan(convIdx);
    expect(within(sidebar).getByTestId("new-chat")).toBeInTheDocument();
    expect(within(sidebar).getByTestId("shell-settings")).toBeInTheDocument();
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
    // the old backend status footer is gone: 设置 is the only bottom entry,
    // and the server label must not leak into the sidebar (local installs run
    // without any remote server at all).
    expect(within(sidebar).queryByTestId("shell-status")).toBeNull();
    expect(within(sidebar).queryByText("后端在线")).toBeNull();
    expect(within(sidebar).queryByText("后端离线")).toBeNull();
    expect(within(sidebar).queryByText("CPU-3 · 服务器")).toBeNull();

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

  it("opens the 设置 view from the sidebar footer and returns to 对话 on new chat / conversation click", async () => {
    renderShell();
    fireEvent.click(screen.getByTestId("shell-settings"));
    expect(document.title).toBe("Partner · 设置");
    expect(screen.getByTestId("view-settings")).toBeInTheDocument();
    // the chat pane stays mounted (hidden) so switching back never loses state
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "none" });
    await waitFor(() => expect(screen.getByTestId("settings-path-workspace")).toBeInTheDocument());
    expect(screen.getByText("远程服务器")).toBeInTheDocument();
    expect(screen.getByText("API 配置")).toBeInTheDocument();
    expect(screen.getByText("安装与位置")).toBeInTheDocument();
    expect(screen.getByTestId("settings-path-workspace")).toHaveTextContent("/home/user/partner-workspace");
    expect(screen.getByTestId("settings-path-conversations")).toHaveTextContent(
      "/home/user/partner-workspace/conversations",
    );
    expect(screen.getByTestId("settings-path-conversations-row")).toHaveTextContent("3 个对话 · 2.0 KB");
    expect(screen.getByTestId("settings-path-install")).toHaveTextContent("/opt/partner");
    expect(window.location.pathname).toBe("/");

    // opening a conversation (or 新对话) switches back to the chat view
    fireEvent.click(screen.getByText("桌面文件"));
    expect(mocks.chatActions.open).toHaveBeenCalledWith("c2");
    expect(document.title).toBe("Partner · 对话");
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.queryByTestId("view-settings")).toBeNull();

    fireEvent.click(screen.getByTestId("shell-settings"));
    fireEvent.click(screen.getByTestId("new-chat"));
    expect(mocks.chatActions.newChat).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.queryByTestId("view-settings")).toBeNull();
  });

  it("opens the 实时控制台 view from the sidebar and returns to chat on conversation click", () => {
    renderShell();
    fireEvent.click(screen.getByTestId("shell-live"));
    expect(document.title).toBe("Partner · 实时控制台");
    expect(screen.getByTestId("view-live")).toBeInTheDocument();
    const frame = screen.getByTestId("live-console-frame") as HTMLIFrameElement;
    expect(frame.getAttribute("src")).toBe("/cua-live");
    expect(frame.getAttribute("title")).toBe("实时控制台");
    // chat stays mounted (hidden); the settings pane is not rendered
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "none" });
    expect(screen.queryByTestId("view-settings")).toBeNull();

    fireEvent.click(screen.getByText("桌面文件"));
    expect(mocks.chatActions.open).toHaveBeenCalledWith("c2");
    expect(document.title).toBe("Partner · 对话");
    expect(screen.getByTestId("view-chat")).toHaveStyle({ display: "flex" });
    expect(screen.queryByTestId("view-live")).toBeNull();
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
