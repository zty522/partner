import { useEffect, useRef, useState } from "react";
import { MORE_ITEMS, View } from "../lib/views";

// Restrained dropdown that keeps the old pages reachable from the new chat
// shell.  Closes on outside click and on Escape.
export function MoreMenu({
  current,
  onSelect,
}: {
  current: View;
  onSelect: (next: View) => void;
}) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="more-menu" ref={wrapRef}>
      <button
        type="button"
        className={"icon-text-btn" + (open ? " open" : "")}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        更多
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && (
        <div className="more-panel" role="menu">
          {current !== "chat" && (
            <>
              <button
                type="button"
                role="menuitem"
                className="more-item"
                onClick={() => {
                  setOpen(false);
                  onSelect("chat");
                }}
              >
                <span className="more-item-label">回到聊天</span>
                <span className="more-item-hint">继续和 Partner 对话</span>
              </button>
              <div className="more-sep" />
            </>
          )}
          {MORE_ITEMS.map((item) => (
            <button
              key={item.view}
              type="button"
              role="menuitem"
              className={"more-item" + (current === item.view ? " active" : "")}
              onClick={() => {
                setOpen(false);
                onSelect(item.view);
              }}
            >
              <span className="more-item-label">{item.label}</span>
              <span className="more-item-hint">{item.hint}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
