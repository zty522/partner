// Clipboard helper shared by the bubble trace (copy event_type/event_id/...)
// and artifact link copying.  Falls back to a hidden textarea when the async
// clipboard API is unavailable (older WebView2 / non-secure origins).

export async function copyToClipboard(value: string): Promise<void> {
  const text = String(value ?? "");
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
}
