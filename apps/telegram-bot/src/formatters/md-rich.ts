/** A small markdown → rich-message HTML converter for vault notes (the /tasks
 *  note screen and the task screen's quote).
 *
 *  Rich HTML collapses newlines, so every line break is an explicit tag:
 *  `<p>` between paragraphs, `<br/>` inside one. Everything not recognised as
 *  markdown is escaped. */
import { escapeHtml } from "./telegram.js";

const FRONTMATTER = /^---\r?\n[\s\S]*?\r?\n---\s*(\r?\n|$)/;
const LIST_ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const CHECKBOX = /^\[([ xX])\]\s*/;

/** `"` too: a URL ends up inside an attribute. */
function escapeAttr(s: string): string {
  return escapeHtml(s).replaceAll('"', "&quot;");
}

/** Wikilink target → the label to show in its place (the note's name). */
export type LinkLabels = Map<string, string>;

/** One line of inline markdown: code, embeds, wikilinks, links, bold, strike, italic. */
export function inlineRich(text: string, labels?: LinkLabels): string {
  const codes: string[] = [];
  // Code spans are taken out first so nothing inside them is formatted.
  let s = text.replace(/`([^`]+)`/g, (_m, c: string) => {
    codes.push(`<code>${escapeHtml(c)}</code>`);
    return `\u0000${codes.length - 1}\u0000`;
  });
  const links: string[] = [];
  const keep = (html: string) => {
    links.push(html);
    return `\u0001${links.length - 1}\u0001`;
  };
  s = s.replace(/!\[\[([^\]]+)\]\]/g, (_m, t: string) => keep(`🖼 ${escapeHtml(t.split("|")[0]!.trim())}`));
  s = s.replace(/\[\[([^\]]+)\]\]/g, (_m, inner: string) => {
    const [target = "", ...rest] = inner.split("|");
    const alias = rest.join("|").trim();
    return keep(`<i>${escapeHtml(alias || labels?.get(target.trim()) || target.trim())}</i>`);
  });
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label: string, url: string) =>
    /^https?:\/\//i.test(url)
      ? keep(`<a href="${escapeAttr(url)}">${escapeHtml(label)}</a>`)
      : keep(escapeHtml(label)),
  );
  s = escapeHtml(s)
    .replace(/\*\*(.+?)\*\*|__(.+?)__/g, (_m, a?: string, b?: string) => `<b>${a ?? b}</b>`)
    .replace(/~~(.+?)~~/g, "<s>$1</s>")
    .replace(/(^|[^*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\w)/g, "$1<i>$2</i>")
    .replace(/(^|[^_\w])_(?!\s)(.+?)(?<!\s)_(?!\w)/g, "$1<i>$2</i>");
  return s
    .replace(/\u0001(\d+)\u0001/g, (_m, i: string) => links[Number(i)]!)
    .replace(/\u0000(\d+)\u0000/g, (_m, i: string) => codes[Number(i)]!);
}

/** A list item's text, with `[ ]` / `[x]` as ☐ / ☑. */
function itemText(text: string, labels?: LinkLabels): string {
  const box = CHECKBOX.exec(text);
  if (!box) return inlineRich(text, labels);
  return `${box[1] === " " ? "☐" : "☑"} ${inlineRich(text.slice(box[0].length), labels)}`;
}

interface Item { text: string; children: { ordered: boolean; items: string[] } | null }

/** Consecutive list lines as one list, one level of nesting. */
function renderList(lines: string[]): string {
  const top: Item[] = [];
  let ordered = false;
  const baseIndent = LIST_ITEM.exec(lines[0]!)![1]!.length;
  for (const line of lines) {
    const m = LIST_ITEM.exec(line);
    if (!m) {
      // A continuation line belongs to the item above.
      const last = top[top.length - 1];
      if (last) last.text += `<br/>${inlineRich(line.trim())}`;
      continue;
    }
    const [, indent, marker, text] = m;
    const isOrdered = /\d/.test(marker!);
    if (indent!.length > baseIndent && top.length) {
      const parent = top[top.length - 1]!;
      parent.children ??= { ordered: isOrdered, items: [] };
      parent.children.items.push(itemText(text!));
    } else {
      if (!top.length) ordered = isOrdered;
      top.push({ text: itemText(text!), children: null });
    }
  }
  const tag = (o: boolean) => (o ? "ol" : "ul");
  const items = top.map((it) => {
    const sub = it.children
      ? `<${tag(it.children.ordered)}>${it.children.items.map((c) => `<li>${c}</li>`).join("")}</${tag(it.children.ordered)}>`
      : "";
    return `<li>${it.text}${sub}</li>`;
  });
  return `<${tag(ordered)}>${items.join("")}</${tag(ordered)}>`;
}

export function stripFrontmatter(md: string): string {
  return md.replace(FRONTMATTER, "");
}

/** Markdown blocks as rich HTML, each with the length of its source. */
function blocks(md: string): { html: string; size: number }[] {
  const lines = stripFrontmatter(md).replace(/\r\n/g, "\n").split("\n");
  const out: { html: string; size: number }[] = [];
  let i = 0;
  const push = (html: string, src: string[]) => out.push({ html, size: src.join("\n").length });
  while (i < lines.length) {
    const line = lines[i]!;
    const t = line.trim();
    if (!t) { i++; continue; }
    if (t.startsWith("```")) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i]!.trim().startsWith("```")) body.push(lines[i++]!);
      i++; // the closing fence
      push(`<pre>${escapeHtml(body.join("\n"))}</pre>`, body);
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(t);
    if (h) {
      push(h[1]!.length === 1 ? `<h3>${inlineRich(h[2]!)}</h3>` : `<h4>${inlineRich(h[2]!)}</h4>`, [line]);
      i++;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(t)) { push("<hr/>", [line]); i++; continue; }
    if (t.startsWith(">")) {
      const src: string[] = [];
      while (i < lines.length && lines[i]!.trim().startsWith(">")) src.push(lines[i++]!.trim().replace(/^>\s?/, ""));
      push(`<blockquote>${src.map((l) => inlineRich(l)).join("<br/>")}</blockquote>`, src);
      continue;
    }
    if (LIST_ITEM.test(line)) {
      const src: string[] = [];
      while (i < lines.length && lines[i]!.trim() && (LIST_ITEM.test(lines[i]!) || /^\s{2,}\S/.test(lines[i]!))) {
        src.push(lines[i++]!);
      }
      push(renderList(src), src);
      continue;
    }
    const src: string[] = [];
    while (i < lines.length) {
      const l = lines[i]!;
      const lt = l.trim();
      if (!lt || lt.startsWith("```") || lt.startsWith(">") || /^#{1,6}\s/.test(lt) || LIST_ITEM.test(l)) break;
      src.push(lt);
      i++;
    }
    push(`<p>${src.map((l) => inlineRich(l)).join("<br/>")}</p>`, src);
  }
  return out;
}

/** A whole note as rich HTML, cut on a block boundary near `max` source characters. */
export function markdownToRich(md: string, max = 3000): string {
  const all = blocks(md);
  const kept: string[] = [];
  let used = 0;
  for (const b of all) {
    if (kept.length && used + b.size > max) {
      kept.push("<p>…</p>");
      break;
    }
    kept.push(b.html);
    used += b.size;
  }
  return kept.join("");
}

/** The first few lines a person wrote — no headings, no empty checkboxes —
 *  each rendered inline, list markers as • and checkboxes as ☐ / ☑. */
export function markdownExcerpt(md: string, maxLines = 3, labels?: LinkLabels): string {
  return stripFrontmatter(md)
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#") && !l.startsWith("```") && !/^[-*+]\s*(\[[ xX]\])?\s*$/.test(l) && !/^(-{3,}|\*{3,})$/.test(l))
    .slice(0, maxLines)
    .map((l) => {
      const m = LIST_ITEM.exec(l);
      if (m) return `${/\d/.test(m[2]!) ? `${m[2]} ` : CHECKBOX.test(m[3]!) ? "" : "• "}${itemText(m[3]!, labels)}`;
      return inlineRich(l.replace(/^>\s?/, ""), labels);
    })
    .join("<br/>");
}
