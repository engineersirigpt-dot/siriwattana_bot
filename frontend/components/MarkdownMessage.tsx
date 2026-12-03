"use client";

import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { Check, Copy } from "lucide-react";
import "highlight.js/styles/github.css";
import { translateJobs } from "@/components/chat/TranslationCard";

type Props = { text: string };

// The plain text of a rendered Markdown node (a table cell's content).
function cellText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(cellText).join("");
  if (node && typeof node === "object" && "props" in (node as object)) {
    return cellText((node as { props?: { children?: unknown } }).props?.children);
  }
  return "";
}

export function MarkdownMessage({ text: raw }: Props) {
  // a chat-started translation's job marker is not for reading (the chat
  // pages show a card for it; a shared copy shows just the text)
  const text = translateJobs(raw).text;
  return (
    <div
      // 15px body (prose-sm is 14px). Set on the root so prose's em-based child
      // sizes scale with it; keep the prose-sm spacing rules. Matches the 15px
      // used by the live streaming/typing bubble so text doesn't resize on done.
      style={{ fontSize: "15px" }}
      className="
        md-lists prose prose-sm max-w-none
        text-content leading-relaxed
        prose-headings:font-semibold prose-headings:text-content
        prose-h1:text-xl prose-h1:mt-4 prose-h1:mb-2
        prose-h2:text-lg prose-h2:mt-4 prose-h2:mb-2
        prose-h3:text-base prose-h3:mt-3 prose-h3:mb-1.5
        prose-h4:text-base prose-h4:mt-3 prose-h4:mb-1.5
        prose-p:my-2 prose-p:leading-relaxed
        prose-strong:text-content prose-strong:font-semibold
        prose-em:text-content
        prose-a:text-purple-600 prose-a:no-underline hover:prose-a:underline
        prose-ul:my-2 prose-ol:my-2
        prose-li:my-0.5
        prose-blockquote:border-l-4 prose-blockquote:border-purple-300
        prose-blockquote:bg-purple-50/50 prose-blockquote:py-1 prose-blockquote:px-3
        prose-blockquote:rounded-r prose-blockquote:not-italic
        prose-blockquote:text-content2
        prose-hr:my-4 prose-hr:border-line
        prose-img:rounded-lg prose-img:my-2
      "
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeHighlight]}
        components={{
          table: ({ children }) => (
            <div className="my-3 overflow-x-auto rounded-lg border border-line shadow-sm">
              <table className="min-w-full border-collapse text-sm">{children}</table>
            </div>
          ),
          thead: ({ children }) => (
            <thead className="bg-purple-50">{children}</thead>
          ),
          th: ({ children }) => (
            <th className="border-b border-line px-3 py-2.5 text-left font-semibold text-purple-900 whitespace-nowrap">
              {children}
            </th>
          ),
          tr: ({ children }) => (
            <tr className="border-b border-line last:border-0 hover:bg-surface2/60">
              {children}
            </tr>
          ),
          // wrap only between words; a short cell ("เสร็จสิ้น", a person's name) on one line, a long one (a job
          // name) in a readable width; a table wider than the box scrolls in it (2026-12-03)
          td: ({ children }) => {
            const n = cellText(children).length;
            return (
              <td style={{ overflowWrap: "normal", wordBreak: "normal" }}
                  className={`px-3 py-2.5 align-top text-content2 ${n > 28 ? "min-w-[12rem]" : n <= 20 ? "whitespace-nowrap" : ""}`}>
                {children}
              </td>
            );
          },
          code: ({ className, children, ...rest }) => {
            const isInline = !className;
            if (isInline) {
              return (
                <code
                  className="bg-surface3 text-purple-700 px-1.5 py-0.5 rounded text-[0.875em] font-mono"
                  {...rest}
                >
                  {children}
                </code>
              );
            }
            return (
              <code className={className} {...rest}>
                {children}
              </code>
            );
          },
          pre: ({ children }) => {
            const childArray = Array.isArray(children) ? children : [children];
            const codeText = extractCodeText(childArray);
            return <CodeBlock raw={codeText}>{children}</CodeBlock>;
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function extractCodeText(nodes: unknown): string {
  if (typeof nodes === "string") return nodes;
  if (Array.isArray(nodes)) return nodes.map(extractCodeText).join("");
  if (nodes && typeof nodes === "object" && "props" in (nodes as object)) {
    const props = (nodes as { props?: { children?: unknown } }).props;
    return extractCodeText(props?.children);
  }
  return "";
}

function CodeBlock({
  children,
  raw,
}: {
  children: React.ReactNode;
  raw: string;
}) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(raw);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore — clipboard may be unavailable on http
    }
  }

  return (
    <div className="relative my-3 group">
      <button
        type="button"
        onClick={copy}
        className="absolute top-2 right-2 flex items-center gap-1 px-2 py-1 text-xs rounded-md bg-gray-700/80 hover:bg-gray-600 text-white opacity-0 group-hover:opacity-100 transition-opacity"
        title="คัดลอกโค้ด"
      >
        {copied ? (
          <>
            <Check size={12} /> คัดลอกแล้ว
          </>
        ) : (
          <>
            <Copy size={12} /> คัดลอก
          </>
        )}
      </button>
      <pre className="bg-gray-900 text-gray-100 rounded-lg p-4 overflow-x-auto text-sm">
        {children}
      </pre>
    </div>
  );
}
