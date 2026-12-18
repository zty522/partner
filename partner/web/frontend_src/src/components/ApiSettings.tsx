// API 设置弹窗：在界面里填写/修改 <workspace>/config/api.json。
//
// 密钥只写不读：GET /api/config/api 只回 api_key_configured，api_key 输入框
// 永远不回填；留空保存表示保留已存的值。保存成功后由 Chat 刷新 /api/models。
import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import type { ApiConfigPayload, ApiConfigState, ApiProviderDraft } from "../lib/api";

interface DraftRow {
  key: string;
  name: string;
  base_url: string;
  model: string;
  api_key: string;
  configured: boolean;
  isNew: boolean;
}

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function rowsFromConfig(config: ApiConfigState): DraftRow[] {
  const providers = Array.isArray(config.providers) ? config.providers : [];
  return providers.map((row) => ({
    key: `provider:${row.name}`,
    name: row.name,
    base_url: row.base_url || "",
    model: row.model || "",
    api_key: "",
    configured: Boolean(row.api_key_configured),
    isNew: false,
  }));
}

function validateDraft(rows: DraftRow[], defaultProvider: string): string {
  if (rows.length === 0) return "请至少保留一个 provider";
  const names = rows.map((row) => row.name.trim());
  if (names.some((name) => !name)) return "provider 名称不能为空";
  const seen = new Set<string>();
  for (const name of names) {
    const lower = name.toLowerCase();
    if (seen.has(lower)) return `provider 名称重复：${name}`;
    seen.add(lower);
  }
  const def = defaultProvider.trim();
  if (!def) return "请选择一个默认 provider";
  if (!names.includes(def)) return "默认 provider 不在 provider 列表中，请重新选择";
  return "";
}

export function ApiSettings({
  csrf,
  onClose,
  onSaved,
  embedded = false,
}: {
  csrf: string;
  onClose: () => void;
  onSaved: () => void | Promise<void>;
  embedded?: boolean;
}) {
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [rows, setRows] = useState<DraftRow[]>([]);
  const [defaultProvider, setDefaultProvider] = useState("");
  const [newSeq, setNewSeq] = useState(0);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [savedNotice, setSavedNotice] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError("");
    try {
      const config = await api.apiConfig();
      setRows(rowsFromConfig(config));
      setDefaultProvider((config.default_provider || "").trim());
    } catch (err: unknown) {
      setLoadError(errText(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (embedded) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [embedded, onClose]);

  const updateRow = (key: string, patch: Partial<DraftRow>) => {
    setRows((prev) => prev.map((row) => (row.key === key ? { ...row, ...patch } : row)));
    setFormError("");
  };

  const addProvider = () => {
    const next = newSeq + 1;
    setNewSeq(next);
    setRows((prev) => [
      ...prev,
      {
        key: `new:${next}`,
        name: "",
        base_url: "",
        model: "",
        api_key: "",
        configured: false,
        isNew: true,
      },
    ]);
    setFormError("");
  };

  const removeProvider = (row: DraftRow) => {
    setRows((prev) => prev.filter((item) => item.key !== row.key));
    if (row.name.trim() && defaultProvider.trim() === row.name.trim()) setDefaultProvider("");
    setFormError("");
  };

  const selectDefault = (value: string) => {
    setDefaultProvider(value);
    setFormError("");
  };

  const handleSave = async () => {
    if (saving || loading) return;
    setSaveError("");
    setSavedNotice("");
    setFormError("");
    const validation = validateDraft(rows, defaultProvider);
    if (validation) {
      setFormError(validation);
      return;
    }
    const payload: ApiConfigPayload = {
      default_provider: defaultProvider.trim(),
      apis: {},
    };
    for (const row of rows) {
      const entry: ApiProviderDraft = {
        base_url: row.base_url.trim(),
        model: row.model.trim(),
      };
      const apiKey = row.api_key.trim();
      if (apiKey) entry.api_key = apiKey;
      payload.apis[row.name.trim()] = entry;
    }
    setSaving(true);
    try {
      const config = await api.saveApiConfig(payload, csrf);
      setRows(rowsFromConfig(config));
      setDefaultProvider((config.default_provider || "").trim());
      setSavedNotice("已保存，新的 API 配置已生效。密钥不会回显，也不会写进日志。");
      try {
        await onSaved();
      } catch {
        /* the chat page surfaces model refresh errors next to the model picker */
      }
    } catch (err: unknown) {
      setSaveError(errText(err));
    } finally {
      setSaving(false);
    }
  };

  const names = rows.map((row) => row.name.trim()).filter(Boolean);
  const defaultValue = names.includes(defaultProvider.trim()) ? defaultProvider.trim() : "";
  const errorMessage = formError || saveError;

  return (
    <div
      className={embedded ? "api-settings-embedded" : "api-settings-backdrop"}
      data-testid="api-settings"
      data-embedded={embedded ? "true" : undefined}
      role={embedded ? "region" : "dialog"}
      aria-modal={embedded ? undefined : true}
      aria-label="API 设置"
    >
      <div className={embedded ? "api-settings-panel is-embedded" : "api-settings-panel"}>
        <div className="api-settings-head">
          <div className="api-settings-title-wrap">
            <h2 className="api-settings-title">API 设置</h2>
            <p className="api-settings-sub">
              保存到本机 workspace 的 <code>config/api.json</code>。密钥只写不读：保存后不会回显，
              也不会写进日志或对话记录。
            </p>
          </div>
          {embedded ? null : (
            <button type="button" className="ghost api-settings-close" onClick={onClose}>
              关闭
            </button>
          )}
        </div>

        {loading ? (
          <div className="api-settings-loading">正在读取 API 配置…</div>
        ) : loadError ? (
          <div className="api-settings-error" role="alert">
            <span>读取 API 配置失败：{loadError}</span>
            <button type="button" className="ghost" onClick={() => void load()}>
              重试
            </button>
          </div>
        ) : (
          <>
            {savedNotice ? (
              <div className="api-settings-success" role="status">
                {savedNotice}
              </div>
            ) : null}
            {errorMessage ? (
              <div className="api-settings-error" role="alert">
                保存失败：{errorMessage}
              </div>
            ) : null}

            <label className="api-settings-default">
              <span>默认 provider</span>
              <select
                aria-label="默认 provider"
                data-testid="api-settings-default"
                value={defaultValue}
                onChange={(event) => selectDefault(event.target.value)}
              >
                {!defaultValue ? <option value="">请选择默认 provider</option> : null}
                {names.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>

            <div className="api-settings-rows">
              {rows.map((row, index) => {
                const label = row.name.trim() || `新 provider ${index + 1}`;
                return (
                  <div
                    className="api-settings-row"
                    data-testid={`api-settings-row-${index}`}
                    key={row.key}
                  >
                    <div className="api-settings-row-head">
                      {row.isNew ? (
                        <input
                          className="api-settings-name-input"
                          type="text"
                          aria-label="新 provider 名称"
                          data-testid={`api-settings-name-${index}`}
                          placeholder="provider 名称（如 deepseek）"
                          value={row.name}
                          spellCheck={false}
                          onChange={(event) => {
                            const nextName = event.target.value;
                            const oldName = row.name.trim();
                            updateRow(row.key, { name: nextName });
                            if (oldName && defaultProvider.trim() === oldName) {
                              setDefaultProvider(nextName.trim());
                            }
                          }}
                        />
                      ) : (
                        <span className="api-settings-provider-name">{row.name}</span>
                      )}
                      <span
                        className={"api-settings-badge" + (row.configured ? " is-on" : "")}
                      >
                        {row.configured ? "已配置" : "未配置"}
                      </span>
                      {row.isNew ? (
                        <button
                          type="button"
                          className="ghost api-settings-remove"
                          onClick={() => removeProvider(row)}
                        >
                          移除
                        </button>
                      ) : null}
                    </div>
                    <div className="api-settings-fields">
                      <label>
                        <span>Base URL</span>
                        <input
                          type="text"
                          aria-label={`${label} 的 Base URL`}
                          data-testid={`api-settings-base-url-${index}`}
                          placeholder="https://your-endpoint/v1"
                          value={row.base_url}
                          spellCheck={false}
                          onChange={(event) => updateRow(row.key, { base_url: event.target.value })}
                        />
                      </label>
                      <label>
                        <span>模型</span>
                        <input
                          type="text"
                          aria-label={`${label} 的模型`}
                          data-testid={`api-settings-model-${index}`}
                          placeholder="模型名称（如 deepseek-chat）"
                          value={row.model}
                          spellCheck={false}
                          onChange={(event) => updateRow(row.key, { model: event.target.value })}
                        />
                      </label>
                      <label className="api-settings-key-field">
                        <span>API Key</span>
                        <input
                          type="password"
                          aria-label={`${label} 的 API Key`}
                          data-testid={`api-settings-api-key-${index}`}
                          autoComplete="new-password"
                          spellCheck={false}
                          placeholder={
                            row.configured ? "已配置，留空保持不变" : "未配置，请填写 API Key"
                          }
                          value={row.api_key}
                          onChange={(event) => updateRow(row.key, { api_key: event.target.value })}
                        />
                        <span className="api-settings-hint">
                          {row.configured
                            ? "已配置密钥；留空保存表示保持不变。"
                            : "尚未配置密钥：填写后保存即可使用；使用默认 provider 时必须填写。"}
                        </span>
                      </label>
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="api-settings-actions">
              <button type="button" className="ghost" onClick={addProvider}>
                新增 provider
              </button>
              <span className="api-settings-actions-spacer" />
              {embedded ? null : (
                <button type="button" className="ghost" onClick={onClose}>
                  取消
                </button>
              )}
              <button
                type="button"
                className="btn-primary api-settings-save"
                disabled={saving}
                onClick={() => void handleSave()}
              >
                {saving ? "保存中…" : "保存"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
