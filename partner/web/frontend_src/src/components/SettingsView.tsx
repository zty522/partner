// 设置界面：远程服务器 / API 配置 / 安装与位置（安装目录、工作区、对话记录）。
//
// 由左侧栏底部的「设置」入口切到；右侧主区显示本视图，对话区保持挂载，
// 切回任一对话时聊天状态不丢。远程扩展只是其中一个功能：不连接时本机独立运行。
import { useCallback, useEffect, useState } from "react";
import { ApiSettings } from "./ApiSettings";
import { api } from "../lib/api";
import type { RemoteStatus, SettingsOverview } from "../lib/api";

type OpenTarget = "workspace" | "conversations" | "install" | "desktop_home";

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function fmtBytes(value: number): string {
  const n = Number(value) || 0;
  if (n < 1024) return `${Math.round(n)} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function fallbackCopy(text: string): boolean {
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard
      .writeText(text)
      .then(() => true)
      .catch(() => fallbackCopy(text));
  }
  return Promise.resolve(fallbackCopy(text));
}

const REMOTE_STATE_LABELS: Record<string, string> = {
  unconfigured: "未配置",
  disconnected: "未连接",
  connecting: "连接中…",
  connected: "已连接",
  failed: "连接失败",
};

interface SettingRowProps {
  label: string;
  value: string;
  note?: string;
  testId: string;
  copied: string;
  onCopy: (value: string) => void;
  onOpen?: (target: OpenTarget) => void;
  target?: OpenTarget;
  opening: string;
  openLabel?: string;
}

function SettingRow({
  label,
  value,
  note,
  testId,
  copied,
  onCopy,
  onOpen,
  target,
  opening,
  openLabel = "打开文件夹",
}: SettingRowProps) {
  return (
    <div className="settings-row" data-testid={`${testId}-row`}>
      <div className="settings-row-main">
        <span className="settings-row-label">{label}</span>
        <code className="settings-row-value" data-testid={testId}>
          {value || "—"}
        </code>
        {note ? <span className="settings-row-note">{note}</span> : null}
      </div>
      <div className="settings-row-actions">
        {value ? (
          <button type="button" className="ghost settings-copy" onClick={() => onCopy(value)}>
            {copied === value ? "已复制" : "复制"}
          </button>
        ) : null}
        {onOpen && target ? (
          <button
            type="button"
            className="ghost settings-open"
            data-testid={`${testId}-open`}
            disabled={opening === target}
            onClick={() => onOpen(target)}
          >
            {opening === target ? "打开中…" : openLabel}
          </button>
        ) : null}
      </div>
    </div>
  );
}

interface RemoteFormState {
  base_url: string;
  token: string;
  label: string;
}

export function SettingsView({ csrf }: { csrf: string }) {
  const [overview, setOverview] = useState<SettingsOverview | null>(null);
  const [overviewError, setOverviewError] = useState("");
  const [remote, setRemote] = useState<RemoteStatus | null>(null);
  const [remoteError, setRemoteError] = useState("");
  const [remoteBusy, setRemoteBusy] = useState(false);
  const [remoteForm, setRemoteForm] = useState<RemoteFormState>({ base_url: "", token: "", label: "" });
  const [remoteNotice, setRemoteNotice] = useState("");
  const [remoteFormError, setRemoteFormError] = useState("");
  const [opening, setOpening] = useState("");
  const [openNotice, setOpenNotice] = useState("");
  const [openError, setOpenError] = useState("");
  const [copied, setCopied] = useState("");

  const loadOverview = useCallback(async () => {
    try {
      setOverview(await api.settingsOverview());
      setOverviewError("");
    } catch (err) {
      setOverviewError(errText(err));
    }
  }, []);

  const loadRemote = useCallback(async () => {
    try {
      const result = await api.remoteStatus();
      const snapshot =
        (result && (result as { remote?: RemoteStatus }).remote) || (result as unknown as RemoteStatus);
      setRemote(snapshot);
      setRemoteError("");
      setRemoteForm((prev) => ({
        ...prev,
        base_url: prev.base_url || String(snapshot.base_url || ""),
        label: prev.label || String(snapshot.label || ""),
      }));
    } catch (err) {
      setRemoteError(errText(err));
    }
  }, []);

  useEffect(() => {
    void loadOverview();
    void loadRemote();
  }, [loadOverview, loadRemote]);

  const handleApiSaved = useCallback(async () => {
    window.dispatchEvent(new Event("partner:api-config-saved"));
    await loadOverview();
  }, [loadOverview]);

  const handleRemoteConnect = async () => {
    if (remoteBusy) return;
    setRemoteFormError("");
    setRemoteNotice("");
    const base_url = remoteForm.base_url.trim();
    if (!base_url) {
      setRemoteFormError("请填写服务器地址（经 SSH 隧道转发的本机地址，例如 http://127.0.0.1:8766）");
      return;
    }
    setRemoteBusy(true);
    try {
      const result = await api.remoteConnect(
        { base_url, token: remoteForm.token, label: remoteForm.label.trim() },
        csrf,
      );
      const nextRemote = (result && result.remote) || null;
      if (nextRemote) setRemote(nextRemote);
      else await loadRemote();
      setRemoteNotice("已连接远程服务器。");
      setRemoteForm((prev) => ({ ...prev, token: "" }));
    } catch (err) {
      setRemoteFormError(errText(err));
      await loadRemote();
    } finally {
      setRemoteBusy(false);
    }
  };

  const handleRemoteDisconnect = async () => {
    if (remoteBusy) return;
    setRemoteFormError("");
    setRemoteNotice("");
    setRemoteBusy(true);
    try {
      const result = await api.remoteDisconnect(csrf);
      if (result && result.remote) setRemote(result.remote);
      else await loadRemote();
      setRemoteNotice("已断开远程连接。");
    } catch (err) {
      setRemoteFormError(errText(err));
      await loadRemote();
    } finally {
      setRemoteBusy(false);
    }
  };

  const handleCopy = async (value: string) => {
    const ok = await copyText(value);
    if (ok) {
      setCopied(value);
      window.setTimeout(() => setCopied((prev) => (prev === value ? "" : prev)), 1600);
    } else {
      setOpenError("复制失败，请手动选中路径复制。");
    }
  };

  const handleOpen = async (target: OpenTarget) => {
    setOpening(target);
    setOpenNotice("");
    setOpenError("");
    try {
      const result = await api.openSettingsFolder(target, csrf);
      if (result.ok === false || result.opened === false) {
        setOpenError(result.error || "无法打开文件夹");
      } else {
        setOpenNotice(`已打开：${result.path || ""}`);
      }
    } catch (err) {
      setOpenError(errText(err));
    } finally {
      setOpening("");
    }
  };

  const remoteState = String(remote?.state || "unconfigured");
  const remoteConfigured = Boolean(remote?.configured) || remoteState === "connected" || remoteState === "disconnected";
  const conversations = overview?.conversations;

  return (
    <section className="settings-view" data-testid="settings-view" aria-label="设置">
      <header className="settings-head">
        <h2 className="settings-title">设置</h2>
        <p className="settings-sub">
          本机安装的位置、模型 API 与远程服务器。远程只是其中一个功能：不连接时 Partner 在本机独立运行。
        </p>
      </header>

      <section className="settings-section" data-testid="settings-section-remote">
        <div className="settings-section-head">
          <h3 className="settings-section-title">远程服务器</h3>
          <span className="settings-section-sub">可选</span>
        </div>
        <p className="settings-section-desc">
          通过 SSH 隧道连接另一台机器上运行的 Partner 核心（地址形如 <code>http://127.0.0.1:8766</code>），
          对话与工作区在那台机器上；不连接时只使用本机。
        </p>
        {remoteError ? (
          <div className="settings-error" role="alert">
            读取远程状态失败：{remoteError}
          </div>
        ) : null}
        <div className="settings-remote-status">
          <span className={`settings-remote-dot state-${remoteState}`} aria-hidden="true" />
          <span data-testid="settings-remote-state">
            状态：{REMOTE_STATE_LABELS[remoteState] || remoteState}
          </span>
          {remote?.label ? <span className="settings-remote-label">{remote.label}</span> : null}
          {remote?.base_url ? <code className="settings-remote-url">{remote.base_url}</code> : null}
        </div>
        {remote?.message ? (
          <p className="settings-section-desc" data-testid="settings-remote-message">
            {remote.message}
          </p>
        ) : null}
        {remote?.last_error ? (
          <div className="settings-error" role="alert">
            {remote.last_error}
          </div>
        ) : null}
        <div className="settings-form">
          <label>
            <span>服务器地址</span>
            <input
              type="text"
              data-testid="settings-remote-base-url"
              placeholder="http://127.0.0.1:8766"
              spellCheck={false}
              value={remoteForm.base_url}
              onChange={(event) => setRemoteForm((prev) => ({ ...prev, base_url: event.target.value }))}
            />
          </label>
          <label>
            <span>访问令牌</span>
            <input
              type="password"
              data-testid="settings-remote-token"
              autoComplete="off"
              placeholder="远程服务器的访问令牌（留空表示沿用已存令牌）"
              spellCheck={false}
              value={remoteForm.token}
              onChange={(event) => setRemoteForm((prev) => ({ ...prev, token: event.target.value }))}
            />
          </label>
          <label>
            <span>显示名称</span>
            <input
              type="text"
              data-testid="settings-remote-label"
              placeholder="可选，例如：实验室服务器"
              spellCheck={false}
              value={remoteForm.label}
              onChange={(event) => setRemoteForm((prev) => ({ ...prev, label: event.target.value }))}
            />
          </label>
          <div className="settings-form-actions">
            <button
              type="button"
              className="btn-primary"
              data-testid="settings-remote-connect"
              disabled={remoteBusy}
              onClick={() => void handleRemoteConnect()}
            >
              {remoteBusy ? "处理中…" : "连接"}
            </button>
            {remoteConfigured ? (
              <button
                type="button"
                className="ghost"
                data-testid="settings-remote-disconnect"
                disabled={remoteBusy}
                onClick={() => void handleRemoteDisconnect()}
              >
                断开连接
              </button>
            ) : null}
          </div>
          {remoteFormError ? (
            <div className="settings-error" role="alert" data-testid="settings-remote-error">
              {remoteFormError}
            </div>
          ) : null}
          {remoteNotice ? (
            <div className="settings-success" role="status">
              {remoteNotice}
            </div>
          ) : null}
        </div>
      </section>

      <section className="settings-section" data-testid="settings-section-api">
        <div className="settings-section-head">
          <h3 className="settings-section-title">API 配置</h3>
        </div>
        <ApiSettings csrf={csrf} embedded onClose={() => undefined} onSaved={handleApiSaved} />
      </section>

      <section className="settings-section" data-testid="settings-section-install">
        <div className="settings-section-head">
          <h3 className="settings-section-title">安装与位置</h3>
          {overview ? (
            <span className="settings-section-sub" data-testid="settings-version">
              v{overview.version}
            </span>
          ) : null}
        </div>
        {overviewError ? (
          <div className="settings-error" role="alert">
            读取安装信息失败：{overviewError}
            <button type="button" className="ghost" onClick={() => void loadOverview()}>
              重试
            </button>
          </div>
        ) : null}
        {!overview && !overviewError ? (
          <div className="settings-loading">正在读取安装信息…</div>
        ) : null}
        {overview ? (
          <>
            <div className="settings-rows">
              <SettingRow
                label="安装目录"
                value={overview.install_dir}
                note="程序代码与安装脚本所在位置"
                testId="settings-path-install"
                copied={copied}
                onCopy={(value) => void handleCopy(value)}
                onOpen={handleOpen}
                target="install"
                opening={opening}
              />
              <SettingRow
                label="工作区（workspace）"
                value={overview.workspace}
                note="对话、状态、产物与 config/api.json 都在这里"
                testId="settings-path-workspace"
                copied={copied}
                onCopy={(value) => void handleCopy(value)}
                onOpen={handleOpen}
                target="workspace"
                opening={opening}
              />
              {overview.desktop_home ? (
                <SettingRow
                  label="数据根目录"
                  value={overview.desktop_home}
                  note="桌面端的应用数据目录（含 workspace 与运行状态）"
                  testId="settings-path-desktop-home"
                  copied={copied}
                  onCopy={(value) => void handleCopy(value)}
                  onOpen={handleOpen}
                  target="desktop_home"
                  opening={opening}
                />
              ) : null}
              <SettingRow
                label="对话记录"
                value={conversations?.path || ""}
                note={conversations ? `${conversations.count} 个对话 · ${fmtBytes(conversations.bytes)}` : ""}
                testId="settings-path-conversations"
                copied={copied}
                onCopy={(value) => void handleCopy(value)}
                onOpen={handleOpen}
                target="conversations"
                opening={opening}
              />
              <SettingRow
                label="API 配置文件"
                value={overview.api_config?.path || ""}
                note={overview.api_config?.present ? "已配置" : "尚未配置：在上方「API 配置」里填写"}
                testId="settings-path-api-config"
                copied={copied}
                onCopy={(value) => void handleCopy(value)}
                opening={opening}
              />
            </div>
            <p className="settings-section-desc" data-testid="settings-platform">
              运行环境：{overview.platform?.os} {overview.platform?.release} · Python {overview.platform?.python}
            </p>
            {openNotice ? (
              <div className="settings-success" role="status">
                {openNotice}
              </div>
            ) : null}
            {openError ? (
              <div className="settings-error" role="alert">
                {openError}
              </div>
            ) : null}
          </>
        ) : null}
      </section>
    </section>
  );
}
