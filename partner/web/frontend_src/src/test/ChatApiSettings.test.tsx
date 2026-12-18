// Chat composer → 「API 设置」：打开弹窗、保存后刷新 /api/models 并显示新模型。
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mockApi = vi.hoisted(() => ({
  healthz: vi.fn(async () => ({ ok: true })),
  models: vi.fn(),
  apiConfig: vi.fn(),
  saveApiConfig: vi.fn(),
  listConversations: vi.fn(async () => ({ conversations: [], total: 0, has_more: false })),
  listApprovals: vi.fn(async () => ({ approvals: [], server_time: Math.floor(Date.now() / 1000) })),
  cuaStatus: vi.fn(async () => ({ enabled: true })),
  cuaApprovals: vi.fn(async () => ({ approvals: [], server_time: Math.floor(Date.now() / 1000) })),
  cuaActions: vi.fn(async () => ({ actions: [] })),
  cuaEvents: vi.fn(async () => ({ events: [] })),
  decideApproval: vi.fn(async () => ({ ok: true })),
  decideCuaApproval: vi.fn(async () => ({ ok: true })),
  postTurn: vi.fn(async () => ({ conversation_id: "conv_test", job_id: "job_test" })),
  getConversation: vi.fn(async () => ({ conversation_id: "conv_test", title: "新对话", messages: [] })),
  renameConversation: vi.fn(async () => ({ ok: true })),
  finalizeTurn: vi.fn(async () => ({ ok: true })),
  workResult: vi.fn(async () => ({ result: null })),
}));

vi.mock("../lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/api")>();
  return { ...actual, api: { ...actual.api, ...mockApi } };
});

import { Chat } from "../pages/Chat";

const OLD_CATALOG = {
  default: "fake-model",
  models: [{ id: "fake-model", model: "fake-model", provider: "fake", label: "fake-model" }],
};

const NEW_CATALOG = {
  default: "deepseek-chat",
  models: [
    { id: "deepseek-chat", model: "deepseek-chat", provider: "deepseek", label: "deepseek-chat" },
  ],
};

const CONFIG = {
  default_provider: "fake",
  providers: [
    {
      name: "fake",
      base_url: "https://fake.example/v1",
      model: "fake-model",
      api_key_configured: true,
    },
  ],
};

beforeEach(() => {
  window.localStorage.clear();
  vi.clearAllMocks();
  mockApi.models
    .mockResolvedValueOnce(OLD_CATALOG)
    .mockResolvedValue(NEW_CATALOG);
  mockApi.apiConfig.mockResolvedValue(CONFIG);
  mockApi.saveApiConfig.mockResolvedValue({
    default_provider: "deepseek",
    providers: [
      ...CONFIG.providers,
      {
        name: "deepseek",
        base_url: "https://api.deepseek.example/v1",
        model: "deepseek-chat",
        api_key_configured: true,
      },
    ],
  });
});

afterEach(() => cleanup());

describe("Chat API settings entry", () => {
  it("opens the API 设置 modal from the composer bar and reloads /api/models after saving", async () => {
    const user = userEvent.setup();
    render(<Chat csrf="csrf-test" />);

    const picker = await screen.findByLabelText("选择模型");
    await waitFor(() => expect(picker).toHaveValue("fake-model"));
    expect(mockApi.models).toHaveBeenCalledTimes(1);

    const openBtn = screen.getByTestId("open-api-settings");
    expect(openBtn).toHaveTextContent("API 设置");
    expect(openBtn.closest(".composer-bar")).toBeTruthy();
    // 按钮与模型选择器同在 composer-bar 内
    expect(openBtn.closest(".composer-bar")?.querySelector(".model-select")).toBeTruthy();

    await user.click(openBtn);
    const dialog = await screen.findByRole("dialog", { name: "API 设置" });
    expect(dialog).toBeInTheDocument();
    expect(await screen.findByTestId("api-settings-row-0")).toBeInTheDocument();
    expect(mockApi.apiConfig).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(mockApi.saveApiConfig).toHaveBeenCalledTimes(1));
    expect(mockApi.saveApiConfig).toHaveBeenCalledWith(
      {
        default_provider: "fake",
        apis: { fake: { base_url: "https://fake.example/v1", model: "fake-model" } },
      },
      "csrf-test",
    );

    // 保存成功后通过现有 models 刷新路径重新读取模型列表
    await waitFor(() => expect(mockApi.models).toHaveBeenCalledTimes(2));
    expect(await screen.findByRole("status")).toHaveTextContent("已保存");
    await waitFor(() => expect(picker).toHaveValue("deepseek-chat"));
    expect(screen.getByRole("option", { name: "deepseek-chat · deepseek" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "关闭" }));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "API 设置" })).not.toBeInTheDocument(),
    );
  });
});
