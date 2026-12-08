// The console has exactly two pages now: the chat page (/) and the
// workbench (/work).  Both are real URLs handled by the server with the same
// index.html; switching between them uses history.pushState so the page never
// reloads.

export type Page = "chat" | "work";

export function pageFromPath(pathname: string): Page {
  const value = String(pathname || "").replace(/\/+$/, "");
  return value === "/work" ? "work" : "chat";
}

export function pathForPage(page: Page): string {
  return page === "work" ? "/work" : "/";
}

export function pageLabel(page: Page): string {
  return page === "work" ? "工作台" : "对话";
}
