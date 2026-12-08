// Shared view registry.  The console is now two surfaces only: the chat
// home page and a single scrolling "管理" page.  The old seven pages are
// intentionally unreachable from the UI.
export type View = "chat" | "manage";

export function viewLabel(view: View): string {
  return view === "manage" ? "管理" : "对话";
}
