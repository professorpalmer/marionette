import type { Nodes, Root } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { gfmFromMarkdown } from "mdast-util-gfm";
import { gfm } from "micromark-extension-gfm";

/** At most `length` characters as a reader counts them: no accent or emoji is cut in half. */
export function cutText(text: string, length: number): string {
  if (text.length <= length) return text;
  let end = 0;
  let count = 0;
  for (const { index, segment } of new Intl.Segmenter().segment(text)) {
    if (count >= length) break;
    count += 1;
    end = index + segment.length;
  }
  return text.slice(0, end);
}

/** The Markdown tree of a text, by the same parser as the chat (`react-markdown`). */
function parse(source: string): Root {
  return fromMarkdown(source, { extensions: [gfm()], mdastExtensions: [gfmFromMarkdown()] });
}

/** Two bold titles with nothing between them (Codex) are two titles. */
const GLUED_TITLES = /(?<=[^\s*])\*{4}(?=[^\s*])/g;

const start = (node: Nodes) => node.position?.start.offset ?? 0;
const end = (node: Nodes) => node.position?.end.offset ?? 0;

/**
 * Markdown reads these as bold or italic. In a thought they are math
 * (`x**2 + y**2`, `2*3*4`) and names (`__init__`), so they stay.
 */
function isPlain(node: Nodes, source: string): boolean {
  return (node.type === "strong" || node.type === "emphasis")
    && (/\w/.test(source[start(node) - 1] ?? "") || /^__\w+__$/.test(source.slice(start(node), end(node))));
}

/** The words of one node, with no marks. */
function words(node: Nodes, source: string): string {
  if ("alt" in node) return node.alt ?? "";
  if (node.type === "text") return node.value.replace(GLUED_TITLES, " ");
  if (node.type === "break") return "\n";
  if (isPlain(node, source)) return source.slice(start(node), end(node));
  if ("children" in node) return node.children.map((child) => words(child, source)).join(node.type === "tableRow" ? " " : "");
  return "value" in node ? node.value : "";
}

/** The words of each paragraph, title, code block and table row, in order. */
export function plainBlocks(text: string): string[] {
  const source = String(text || "").replace(/\r\n/g, "\n");
  const blocks: string[] = [];
  const walk = (node: Nodes) => {
    if (["root", "list", "listItem", "blockquote", "table"].includes(node.type) && "children" in node) {
      node.children.forEach(walk);
      return;
    }
    // A bullet character is a list mark that Markdown does not know.
    const block = words(node, source).replace(/^\s*\u2022[ \t]*/gm, "").trim();
    if (block) blocks.push(block);
  };
  walk(parse(source));
  return blocks;
}

/**
 * Plain text for the body of an open thought and for folded plan narration: no
 * bold, italic, strike, link, image or title marks. Every other character stays.
 * `keepCode` leaves the backticks for a text that Markdown draws.
 */
export function normalizePlainTextNarration(text: string, keepCode = false): string {
  const source = String(text || "").replace(/\r\n/g, "\n");
  let out = "";
  let at = 0;
  const drop = (from: number, to: number, instead = "") => {
    out += source.slice(at, from) + instead;
    at = to;
  };
  const walk = (node: Nodes) => {
    if ("alt" in node) drop(start(node), end(node), node.alt ?? "");
    // The address of a reference has no words.
    else if (node.type === "definition") drop(start(node), end(node));
    else if (node.type === "inlineCode" && !keepCode) drop(start(node), end(node), node.value);
    if (node.type === "text") {
      for (const glue of source.slice(start(node), end(node)).matchAll(GLUED_TITLES)) {
        drop(start(node) + glue.index, start(node) + glue.index + 4, " ");
      }
    }
    if (!("children" in node)) return;
    const marked = ["strong", "emphasis", "delete", "link", "linkReference", "heading"].includes(node.type)
      && !isPlain(node, source);
    const first = node.children[0];
    const last = node.children[node.children.length - 1];
    if (marked) drop(start(node), first ? start(first) : end(node));
    node.children.forEach(walk);
    if (marked && last) drop(end(last), end(node));
  };
  walk(parse(source));
  return (out + source.slice(at))
    .replace(/[ \t]+$/gm, "")
    .replace(/^\n+/, "")
    .replace(/\n+$/, "");
}
