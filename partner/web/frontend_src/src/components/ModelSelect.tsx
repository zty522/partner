// Shared model picker state type + the <select> itself.  Rendered both in the
// top bar and above the composer; both instances share one catalog + selection
// so changing one updates the other.
import type { ModelOption } from "../lib/api";

export interface ModelPickerState {
  models: ModelOption[];
  selected: string;
  defaultModel: string;
  loading: boolean;
  error: string;
  onChange: (model: string) => void;
}

export function ModelSelect({
  state,
  compact,
  label,
}: {
  state: ModelPickerState;
  compact?: boolean;
  label?: string;
}) {
  const { models, selected, defaultModel, loading, error, onChange } = state;
  const fallback = models.find((row) => row.model === selected)?.label || selected || "默认模型";
  return (
    <label
      className={"model-select" + (compact ? " compact" : "")}
      title={error ? `模型列表读取失败：${error}` : "选择本次对话使用的模型"}
    >
      <span className="model-select-label">{label || "模型"}</span>
      <select
        aria-label="选择模型"
        value={selected}
        disabled={loading || models.length === 0}
        onChange={(event) => onChange(event.target.value)}
      >
        {models.length === 0 ? (
          <option value={selected}>{loading ? "加载中…" : fallback}</option>
        ) : (
          models.map((row) => (
            <option key={row.id} value={row.model}>
              {row.label || row.model}
              {row.model === defaultModel ? "（默认）" : ""}
            </option>
          ))
        )}
      </select>
    </label>
  );
}
