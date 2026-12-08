// Renders backend text that may contain markdown-style links such as
// "- [report.pdf](/api/artifacts/xxx/download)".  The work bubble and the
// workbench result summary both use it, so artifact links stay clickable.
import type { ReactNode } from "react";

const LINK_PATTERN = /\[([^\]]+)\]\(([^)\s]+)\)/g;

function safeHref(url: string): string {
  const value = String(url || "").trim();
  if (/^(https?:\/\/|\/)/.test(value)) return value;
  return "";
}

function renderLine(line: string, index: number): ReactNode {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  LINK_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null = LINK_PATTERN.exec(line);
  while (match !== null) {
    if (match.index > cursor) nodes.push(line.slice(cursor, match.index));
    const label = match[1];
    const href = safeHref(match[2]);
    if (href) {
      nodes.push(
        <a key={`link-${index}-${nodes.length}`} href={href} target="_blank" rel="noreferrer">
          {label}
        </a>,
      );
    } else {
      nodes.push(label);
    }
    cursor = match.index + match[0].length;
    match = LINK_PATTERN.exec(line);
  }
  if (cursor < line.length) nodes.push(line.slice(cursor));
  if (nodes.length === 0) nodes.push("\u00A0");
  return <p key={`line-${index}`}>{nodes}</p>;
}

export function RichText({ text, className }: { text: string; className?: string }) {
  const lines = String(text || "").split("\n");
  return (
    <div className={"rich-text" + (className ? " " + className : "")}>
      {lines.map((line, index) => renderLine(line, index))}
    </div>
  );
}
