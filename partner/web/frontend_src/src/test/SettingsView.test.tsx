import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

const apiMocks = vi.hoisted(() => ({
  settingsOverview: vi.fn(async () => ({
    ok: true,
    version: "1.3.98",
    platform: { os: "Linux", release: "6.8", python: "3.10.12" },
    install_dir: "/opt/partner",
    workspace: "/home/user/partner_workspace",
    desktop_home: "",
    conversations: { path: "/home/user/partner_workspace/conversations", count: 2, bytes: 4096 },
    api_config: { path: "/home/user/partner_workspace/config/api.json", present: true },
  })),
  remoteStatus: vi.fn(async () => ({
    ok: true,
    remote: { state: "unconfigured", configured: false },
  })),
  openSettingsFolder: vi.fn(async () => ({
    ok: true,
    opened: true,
    path: "/home/user/partner_workspace",
  })),
  apiConfig: vi.fn(async () => ({
    default_provider: "adream",
    providers: [
      { name: "adream", base_url: "http://example/v1", model: "deepseek-flash", api_key_configured: true },
    ],
  })),
  saveApiConfig: vi.fn(),
  remoteConnect: vi.fn(async () => ({
    ok: true,
    remote: {
      state: "connected",
      configured: true,
      label: "lab",
      base_url: "http://127.0.0.1:8766",
      message: "已连接到远程服务器 lab",
    },
  })),
  remoteDisconnect: vi.fn(async () => ({
    ok: true,
    remote: { state: "disconnected", configured: true },
  })),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, ...apiMocks } };
});

import { SettingsView } from "../components/SettingsView";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("SettingsView (设置: remote server + embedded API settings + install locations)", () => {
  it("renders the remote state, embedded API config and install/workspace/conversation paths", async () => {
    render(<SettingsView csrf="csrf-test" />);
    await waitFor(() => expect(screen.getByTestId("settings-path-workspace")).toBeInTheDocument());
    expect(screen.getByTestId("settings-remote-state").textContent).toContain("未配置");
    expect(screen.getByText("远程服务器")).toBeInTheDocument();
    expect(screen.getByText("API 配置")).toBeInTheDocument();
    expect(screen.getByText("安装与位置")).toBeInTheDocument();
    expect(screen.getByTestId("settings-path-install")).toHaveTextContent("/opt/partner");
    expect(screen.getByTestId("settings-path-workspace")).toHaveTextContent("/home/user/partner_workspace");
    expect(screen.getByTestId("settings-path-conversations")).toHaveTextContent(
      "/home/user/partner_workspace/conversations",
    );
    expect(screen.getByTestId("settings-path-conversations-row")).toHaveTextContent("2 个对话 · 4.0 KB");
    expect(screen.getByTestId("settings-path-api-config")).toHaveTextContent("config/api.json");
    // API settings are embedded (no modal backdrop, no close/cancel buttons)
    expect(screen.getByTestId("api-settings")).toHaveAttribute("data-embedded", "true");
    await waitFor(() => expect(screen.getByTestId("api-settings-default")).toBeInTheDocument());
    expect(screen.queryByText("关闭")).toBeNull();
    expect(screen.getByTestId("settings-section-api")).toBeInTheDocument();
    expect(screen.getByTestId("settings-platform").textContent).toContain("Linux");
  });

  it("opens a folder through the settings API and reports the path", async () => {
    render(<SettingsView csrf="csrf-test" />);
    await waitFor(() => expect(screen.getByTestId("settings-path-workspace-open")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("settings-path-workspace-open"));
    await waitFor(() =>
      expect(apiMocks.openSettingsFolder).toHaveBeenCalledWith("workspace", "csrf-test"),
    );
    await waitFor(() =>
      expect(screen.getByText("已打开：/home/user/partner_workspace")).toBeInTheDocument(),
    );
  });

  it("connects to a remote server and shows the connected state", async () => {
    render(<SettingsView csrf="csrf-test" />);
    await waitFor(() => expect(screen.getByTestId("settings-remote-base-url")).toBeInTheDocument());
    fireEvent.change(screen.getByTestId("settings-remote-base-url"), {
      target: { value: "http://127.0.0.1:8766" },
    });
    fireEvent.change(screen.getByTestId("settings-remote-token"), { target: { value: "tok-123" } });
    fireEvent.click(screen.getByTestId("settings-remote-connect"));
    await waitFor(() =>
      expect(apiMocks.remoteConnect).toHaveBeenCalledWith(
        { base_url: "http://127.0.0.1:8766", token: "tok-123", label: "" },
        "csrf-test",
      ),
    );
    await waitFor(() => expect(screen.getByTestId("settings-remote-state").textContent).toContain("已连接"));
    expect(screen.getByTestId("settings-remote-message")).toBeInTheDocument();
    // once configured, 断开连接 is available
    expect(screen.getByTestId("settings-remote-disconnect")).toBeInTheDocument();
  });
});
