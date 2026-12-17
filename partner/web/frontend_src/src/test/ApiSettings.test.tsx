// API 设置弹窗：读取/保存 config/api.json 的界面契约（密钥只写不读）。
//
// fetch 被 mock，走真实的 lib/api.ts request()：验证 GET /api/config/api、
// POST /api/config/api + X-CSRF、api_key 留空省略、保存后清空密钥输入并提示成功。
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiSettings } from "../components/ApiSettings";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? "OK" : "Error",
    json: async () => body,
  } as unknown as Response;
}

const initialState = {
  default_provider: "qwen",
  providers: [
    {
      name: "qwen",
      base_url: "https://dashscope.example/v1",
      model: "qwen-plus",
      api_key_configured: true,
    },
    {
      name: "openai",
      base_url: "https://api.openai.example/v1",
      model: "",
      api_key_configured: false,
    },
  ],
};

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  cleanup();
});

describe("ApiSettings modal", () => {
  it("loads GET /api/config/api and shows configured state without echoing any key", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(initialState));
    const onClose = vi.fn();
    const onSaved = vi.fn();
    render(<ApiSettings csrf="csrf-test" onClose={onClose} onSaved={onSaved} />);

    expect(await screen.findByTestId("api-settings-row-0")).toBeInTheDocument();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/api/config/api");
    expect(init.credentials).toBe("include");
    expect(init.method).toBeUndefined();
    expect(onClose).not.toHaveBeenCalled();

    expect(screen.getByRole("dialog", { name: "API 设置" })).toBeInTheDocument();
    expect(screen.getByTestId("api-settings-default")).toHaveValue("qwen");

    const configuredKey = screen.getByTestId("api-settings-api-key-0");
    expect(configuredKey).toHaveAttribute("type", "password");
    expect(configuredKey).toHaveAttribute("placeholder", "已配置，留空保持不变");
    expect(configuredKey).toHaveValue("");
    expect(screen.getByTestId("api-settings-base-url-0")).toHaveValue(
      "https://dashscope.example/v1",
    );
    expect(screen.getByTestId("api-settings-model-0")).toHaveValue("qwen-plus");

    const emptyKey = screen.getByTestId("api-settings-api-key-1");
    expect(emptyKey).toHaveAttribute("placeholder", "未配置，请填写 API Key");
    expect(emptyKey).toHaveValue("");
    // 已配置/未配置的状态文案（不泄露密钥本身）
    expect(screen.getByTestId("api-settings-row-0").textContent).toContain("已配置");
    expect(screen.getByTestId("api-settings-row-1").textContent).toContain("未配置");
  });

  it("saves with POST + X-CSRF, omits blank api_key (keeps stored key), adds a provider, clears key inputs and calls onSaved", async () => {
    const savedState = {
      default_provider: "deepseek",
      providers: [
        {
          name: "qwen",
          base_url: "https://qwen.example/v2",
          model: "qwen-max",
          api_key_configured: true,
        },
        {
          name: "openai",
          base_url: "https://api.openai.example/v1",
          model: "",
          api_key_configured: false,
        },
        {
          name: "deepseek",
          base_url: "https://api.deepseek.example/v1",
          model: "deepseek-chat",
          api_key_configured: true,
        },
      ],
    };
    fetchMock
      .mockResolvedValueOnce(jsonResponse(initialState))
      .mockResolvedValueOnce(jsonResponse(savedState));
    const user = userEvent.setup();
    const onSaved = vi.fn(async () => undefined);
    render(<ApiSettings csrf="csrf-test" onClose={vi.fn()} onSaved={onSaved} />);

    await screen.findByTestId("api-settings-row-0");

    // 修改已有 provider 的 Base URL / 模型；API Key 留空 = 保留原值
    await user.clear(screen.getByTestId("api-settings-base-url-0"));
    await user.type(screen.getByTestId("api-settings-base-url-0"), "https://qwen.example/v2");
    await user.clear(screen.getByTestId("api-settings-model-0"));
    await user.type(screen.getByTestId("api-settings-model-0"), "qwen-max");

    // 新增 provider 并把它设为默认
    await user.click(screen.getByRole("button", { name: "新增 provider" }));
    await user.type(screen.getByTestId("api-settings-name-2"), "deepseek");
    await user.type(
      screen.getByTestId("api-settings-base-url-2"),
      "https://api.deepseek.example/v1",
    );
    await user.type(screen.getByTestId("api-settings-model-2"), "deepseek-chat");
    await user.type(screen.getByTestId("api-settings-api-key-2"), "sk-test-deepseek-key");
    await user.selectOptions(screen.getByTestId("api-settings-default"), "deepseek");
    await user.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(url).toBe("/api/config/api");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    const headers = init.headers as Record<string, string>;
    expect(headers["X-CSRF"]).toBe("csrf-test");
    expect(headers["Content-Type"]).toBe("application/json");
    const body = JSON.parse(String(init.body)) as Record<string, unknown>;
    expect(body).toEqual({
      default_provider: "deepseek",
      apis: {
        qwen: { base_url: "https://qwen.example/v2", model: "qwen-max" },
        openai: { base_url: "https://api.openai.example/v1", model: "" },
        deepseek: {
          base_url: "https://api.deepseek.example/v1",
          model: "deepseek-chat",
          api_key: "sk-test-deepseek-key",
        },
      },
    });

    // 成功提示 + 刷新模型列表回调
    expect(await screen.findByRole("status")).toHaveTextContent("已保存");
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));

    // 保存后密钥输入被清空、状态更新为已配置，密钥不再出现在页面里
    const deepseekKey = screen.getByTestId("api-settings-api-key-2") as HTMLInputElement;
    expect(deepseekKey.value).toBe("");
    expect(deepseekKey).toHaveAttribute("placeholder", "已配置，留空保持不变");
    expect(screen.queryByDisplayValue("sk-test-deepseek-key")).toBeNull();
    expect(screen.getByTestId("api-settings-default")).toHaveValue("deepseek");
    expect(screen.getByTestId("api-settings-model-2")).toHaveValue("deepseek-chat");
  });

  it("shows the backend's Chinese 400 reason and does not refresh models", async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse(initialState))
      .mockResolvedValueOnce(
        jsonResponse({ ok: false, error: "默认 provider qwen 缺少可用的 API Key" }, 400),
      );
    const user = userEvent.setup();
    const onSaved = vi.fn();
    render(<ApiSettings csrf="csrf-test" onClose={vi.fn()} onSaved={onSaved} />);

    await screen.findByTestId("api-settings-row-0");
    await user.click(screen.getByRole("button", { name: "保存" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("保存失败：HTTP 400: 默认 provider qwen 缺少可用的 API Key");
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("validates the draft client-side before sending (empty/duplicate provider names)", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(initialState));
    const user = userEvent.setup();
    render(<ApiSettings csrf="csrf-test" onClose={vi.fn()} onSaved={vi.fn()} />);
    await screen.findByTestId("api-settings-row-0");

    await user.click(screen.getByRole("button", { name: "新增 provider" }));
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("保存失败：provider 名称不能为空");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await user.type(screen.getByTestId("api-settings-name-2"), "QWEN");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("保存失败：provider 名称重复：QWEN");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("shows a load error with retry when GET fails", async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ ok: false, error: "读取 config/api.json 失败" }, 500))
      .mockResolvedValueOnce(jsonResponse(initialState));
    const user = userEvent.setup();
    render(<ApiSettings csrf="csrf-test" onClose={vi.fn()} onSaved={vi.fn()} />);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("读取 API 配置失败：HTTP 500: 读取 config/api.json 失败");
    expect(screen.queryByTestId("api-settings-row-0")).toBeNull();

    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByTestId("api-settings-row-0")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("asks for a default provider when the stored default is not in the provider list", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ ...initialState, default_provider: "ghost" }),
    );
    const user = userEvent.setup();
    render(<ApiSettings csrf="csrf-test" onClose={vi.fn()} onSaved={vi.fn()} />);
    await screen.findByTestId("api-settings-row-0");
    expect(screen.getByTestId("api-settings-default")).toHaveValue("");

    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "保存失败：默认 provider 不在 provider 列表中，请重新选择",
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("closes on 取消 / 关闭 / Escape without saving", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(initialState));
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<ApiSettings csrf="csrf-test" onClose={onClose} onSaved={vi.fn()} />);
    await screen.findByTestId("api-settings-row-0");

    await user.click(screen.getByRole("button", { name: "取消" }));
    await user.click(screen.getByRole("button", { name: "关闭" }));
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(3);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
