import { useEffect, useState } from "react";
import "../theme.css";

const THEME_KEY = "partner.accent-theme";
const FONT_KEY = "partner.font-size";

type AccentTheme = { id: string; label: string; color: string };

const THEMES: AccentTheme[] = [
  { id: "crimson", label: "胭脂红", color: "#a61b33" },
  { id: "rose", label: "玫红", color: "#c24163" },
  { id: "indigo", label: "靛蓝", color: "#4f46e5" },
  { id: "teal", label: "松绿", color: "#0f766e" },
  { id: "amber", label: "琥珀", color: "#b45309" },
];

const VALID = new Set(THEMES.map((theme) => theme.id));

function readStoredTheme(): string {
  try {
    const value = String(window.localStorage.getItem(THEME_KEY) || "");
    return VALID.has(value) ? value : "crimson";
  } catch {
    return "crimson";
  }
}

function applyFavicon(theme: string) {
  const link = document.getElementById("brand-favicon") as HTMLLinkElement | null;
  if (link) link.href = `/static/brand/favicon-${theme}.png?v=cb320de9-8b902a87`;
  const touch = document.getElementById("brand-touch-icon") as HTMLLinkElement | null;
  if (touch) touch.href = `/static/brand/favicon-${theme}-180.png?v=cb320de9-8b902a87`;
}

function applyTheme(id: string) {
  const theme = VALID.has(id) ? id : "crimson";
  document.documentElement.dataset.accent = theme;
  const color = THEMES.find((row) => row.id === theme)?.color || "#a61b33";
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", color);
  applyFavicon(theme);
}

function applyFontSizeValue(raw: string | null) {
  const size = Number(raw);
  if (Number.isFinite(size) && size >= 10 && size <= 22) {
    document.documentElement.style.setProperty("--font-scale", String(size / 14));
  }
}

function applyStoredFontSize() {
  try {
    applyFontSizeValue(window.localStorage.getItem(FONT_KEY));
  } catch {
    /* storage may be unavailable */
  }
}

export function ThemeControl() {
  const [theme, setTheme] = useState<string>(() => readStoredTheme());

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  useEffect(() => {
    applyStoredFontSize();
    const onStorage = (event: StorageEvent) => {
      if (event.key === THEME_KEY && event.newValue && VALID.has(event.newValue)) {
        setTheme(event.newValue);
        applyTheme(event.newValue);
      }
      if (event.key === FONT_KEY) applyFontSizeValue(event.newValue);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const choose = (id: string) => {
    setTheme(id);
    applyTheme(id);
    try {
      window.localStorage.setItem(THEME_KEY, id);
    } catch {
      /* current session still applies */
    }
  };

  return (
    <div className="accent-control" role="group" aria-label="界面主题色">
      {THEMES.map((row) => (
        <button
          key={row.id}
          type="button"
          className={"accent-swatch" + (theme === row.id ? " active" : "")}
          style={{ ["--swatch" as string]: row.color }}
          aria-label={`主题色：${row.label}`}
          aria-pressed={theme === row.id}
          title={row.label}
          onClick={() => choose(row.id)}
        />
      ))}
    </div>
  );
}
