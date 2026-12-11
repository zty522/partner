import { useEffect, useState } from "react";

const STORAGE_KEY = "partner.font-size";
const DEFAULT_SIZE = 16;
const MIN_SIZE = 10;
const MAX_SIZE = 22;

function applyFontSize(size: number) {
  document.documentElement.style.setProperty("--font-scale", String(size / 14));
}

export function FontSizeControl() {
  const [size, setSize] = useState<number>(() => {
    try {
      const stored = Number(window.localStorage.getItem(STORAGE_KEY));
      return Number.isFinite(stored) && stored >= MIN_SIZE && stored <= MAX_SIZE
        ? stored
        : DEFAULT_SIZE;
    } catch {
      return DEFAULT_SIZE;
    }
  });

  useEffect(() => {
    applyFontSize(size);
    try {
      window.localStorage.setItem(STORAGE_KEY, String(size));
    } catch {
      /* storage can be unavailable; the current session still works */
    }
  }, [size]);

  return (
    <div className="font-size-control" role="group" aria-label="界面字号">
      <button
        type="button"
        className="font-size-btn"
        aria-label="减小字号"
        title="减小字号"
        disabled={size <= MIN_SIZE}
        onClick={() => setSize((value) => Math.max(MIN_SIZE, value - 1))}
      >
        A−
      </button>
      <span className="font-size-value" title="当前字号（px），与 DSH 一样可调">
        {size}
      </span>
      <button
        type="button"
        className="font-size-btn"
        aria-label="增大字号"
        title="增大字号"
        disabled={size >= MAX_SIZE}
        onClick={() => setSize((value) => Math.min(MAX_SIZE, value + 1))}
      >
        A+
      </button>
    </div>
  );
}
