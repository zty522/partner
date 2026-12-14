import { useState, type ReactNode } from "react";

const INLINE = /\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*|`([^`]+)`/g;

function safeHref(url: string): string {
  const value = String(url || "").trim();
  return /^(https?:\/\/|\/|#)/.test(value) ? value : "";
}

function inlineNodes(line: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let index = 0;
  INLINE.lastIndex = 0;
  let match: RegExpExecArray | null = INLINE.exec(line);
  while (match !== null) {
    if (match.index > cursor) nodes.push(line.slice(cursor, match.index));
    const key = `${keyPrefix}-${index++}`;
    const whole = match[0];
    const label = match[1];
    const href = match[2];
    const bold = match[3];
    const code = match[4];
    if (label !== undefined && href !== undefined) {
      const target = safeHref(href);
      nodes.push(
        target ? (
          <a key={key} href={target} target="_blank" rel="noreferrer">
            {label}
          </a>
        ) : (
          label
        ),
      );
    } else if (bold !== undefined) {
      nodes.push(<strong key={key}>{bold}</strong>);
    } else if (code !== undefined) {
      nodes.push(<code key={key}>{code}</code>);
    } else {
      nodes.push(whole);
    }
    cursor = match.index + whole.length;
    match = INLINE.exec(line);
  }
  if (cursor < line.length) nodes.push(line.slice(cursor));
  return nodes;
}

function Heading({ level, children }: { level: number; children: ReactNode }) {
  if (level <= 1) return <h1 className="rich-heading">{children}</h1>;
  if (level === 2) return <h2 className="rich-heading">{children}</h2>;
  if (level === 3) return <h3 className="rich-heading">{children}</h3>;
  return <h4 className="rich-heading">{children}</h4>;
}

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false);

  async function copyCode() {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(code);
      } else {
        const area = document.createElement("textarea");
        area.value = code;
        area.setAttribute("readonly", "true");
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        try {
          area.select();
          if (!document.execCommand("copy")) return;
        } finally {
          area.remove();
        }
      }
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="rich-code-block" data-language={language}>
      <div className="rich-code-toolbar">
        <span className="rich-code-language">{language || "text"}</span>
        <button type="button" className="rich-code-copy" onClick={() => void copyCode()}>
          {copied ? "已复制" : "复制代码"}
        </button>
      </div>
      <pre className="rich-pre"><code>{code}</code></pre>
    </div>
  );
}

const BULLET = /^\s*[-*+]\s+/;
const ORDERED = /^\s*\d+[.)]\s+/;
const HEADING = /^(#{1,4})\s+(.*)$/;
const QUOTE = /^\s*>\s?/;

export function RichText({ text, className }: { text: string; className?: string }) {
  const lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let key = 0;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }
    if (/^\s*```/.test(line)) {
      const language = line.replace(/^\s*```/, "").trim() || "text";
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) {
        code.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push(<CodeBlock key={`b-${key++}`} language={language} code={code.join("\n")} />);
      continue;
    }
    if (
      line.trim().startsWith('|') &&
      line.trim().endsWith('|') &&
      i + 1 < lines.length &&
      /-{3,}/.test(lines[i + 1])
    ) {
      const tableRows: string[][] = [];
      tableRows.push(line.trim().slice(1, -1).split('|').map((cell) => cell.trim()));
      i += 2;
      while (i < lines.length && lines[i].trim().startsWith('|') && lines[i].trim().endsWith('|')) {
        tableRows.push(lines[i].trim().slice(1, -1).split('|').map((cell) => cell.trim()));
        i += 1;
      }
      const [header, ...rows] = tableRows;
      const payload = [header, ...rows]
        .map((cells) => `| ${cells.join(' | ')} |`)
        .join('\n');
      blocks.push(
        <div key={`b-${key++}`} className='rich-table-block'>
          <button
            type='button'
            className='rich-table-copy'
            onClick={() => {
              void navigator.clipboard?.writeText(payload);
            }}
          >
            复制表格
          </button>
          <table className='rich-table'>
            <thead>
              <tr>
                {header.map((cell, cellIndex) => (
                  <th key={`th-${key}-${cellIndex}`}>{inlineNodes(cell, `th-${key}-${cellIndex}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((cells, rowIndex) => (
                <tr key={`tr-${key}-${rowIndex}`}>
                  {cells.map((cell, cellIndex) => (
                    <td key={`td-${key}-${rowIndex}-${cellIndex}`}>
                      {inlineNodes(cell, `td-${key}-${rowIndex}-${cellIndex}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      const level = heading[1].length;
      blocks.push(
        <Heading key={`b-${key++}`} level={level}>
          {inlineNodes(heading[2], `h-${key}`)}
        </Heading>,
      );
      i += 1;
      continue;
    }
    if (BULLET.test(line)) {
      const items: ReactNode[] = [];
      while (i < lines.length && BULLET.test(lines[i])) {
        const content = lines[i].replace(BULLET, "");
        items.push(<li key={`li-${key}-${items.length}`}>{inlineNodes(content, `li-${key}-${items.length}`)}</li>);
        i += 1;
      }
      blocks.push(<ul key={`b-${key++}`} className="rich-list">{items}</ul>);
      continue;
    }
    if (ORDERED.test(line)) {
      const items: ReactNode[] = [];
      while (i < lines.length && ORDERED.test(lines[i])) {
        const content = lines[i].replace(ORDERED, "");
        items.push(<li key={`oli-${key}-${items.length}`}>{inlineNodes(content, `oli-${key}-${items.length}`)}</li>);
        i += 1;
      }
      blocks.push(<ol key={`b-${key++}`} className="rich-list">{items}</ol>);
      continue;
    }
    if (QUOTE.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i])) {
        quoted.push(lines[i].replace(QUOTE, ""));
        i += 1;
      }
      blocks.push(<blockquote key={`b-${key++}`} className="rich-quote">{inlineNodes(quoted.join("\n"), `q-${key}`)}</blockquote>);
      continue;
    }
    const paragraph: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\s*```/.test(lines[i]) &&
      !HEADING.test(lines[i]) &&
      !BULLET.test(lines[i]) &&
      !ORDERED.test(lines[i]) &&
      !QUOTE.test(lines[i])
    ) {
      paragraph.push(lines[i]);
      i += 1;
    }
    if (paragraph.length === 0) {
      i += 1;
      continue;
    }
    blocks.push(<p key={`b-${key++}`} className="rich-p">{inlineNodes(paragraph.join("\n"), `p-${key}`)}</p>);
  }
  return <div className={"rich-text" + (className ? " " + className : "")}>{blocks}</div>;
}
