// Model picker state, shared by the chat composer and the workbench.
//
// The catalog comes from GET /api/models (one row per provider in the server
// config).  The choice is persisted under one localStorage key so the
// workbench picker is the default for the chat page too.  Only the server's
// default model is enabled for now; the remaining rows are already wired
// through to POST /api/turn's `model` field, they are just marked as reserve.
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import type { ModelOption } from "./api";

export const MODEL_STORAGE_KEY = "partner.model";

export function readStoredModel(): string {
  try {
    return window.localStorage.getItem(MODEL_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

export function storeModel(value: string): void {
  try {
    if (value) window.localStorage.setItem(MODEL_STORAGE_KEY, value);
    else window.localStorage.removeItem(MODEL_STORAGE_KEY);
  } catch {
    /* private mode / storage disabled: the selection simply is not persisted */
  }
}

export interface ModelCatalogState {
  models: ModelOption[];
  // The model that POST /api/turn receives.
  selected: string;
  // The model the server marks as default (the only one enabled right now).
  defaultModel: string;
  loading: boolean;
  error: string;
  setSelected: (model: string) => void;
  // Re-read GET /api/models (e.g. after saving new API settings in the composer).
  reload: () => Promise<void>;
}

export function useModelCatalog(): ModelCatalogState {
  const [models, setModels] = useState<ModelOption[]>([]);
  const [defaultModel, setDefaultModel] = useState("");
  const [selected, setSelectedState] = useState<string>(() => readStoredModel());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const catalog = await api.models();
      const rows = Array.isArray(catalog.models) ? catalog.models : [];
      const fallback =
        catalog.default || rows.find((row) => row.default)?.model || rows[0]?.model || "";
      setModels(rows);
      setDefaultModel(fallback);
      setSelectedState((prev) => {
        const stored = prev || readStoredModel();
        return stored && rows.some((row) => row.model === stored) ? stored : fallback;
      });
      setError("");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const setSelected = useCallback((value: string) => {
    setSelectedState(value);
    storeModel(value);
  }, []);

  return { models, selected, defaultModel, loading, error, setSelected, reload };
}
