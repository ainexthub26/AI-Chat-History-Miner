"use strict";

const MARKDOWN_INLINE = new RegExp([
  String.raw`\\(?<escaped>[\\\x60*_\[\]()|#])`,
  String.raw`(?<html><[^<>\n]*>)`,
  String.raw`(?<ticks>\x60+)(?<code>[^\x60\n]+)\k<ticks>(?!\x60)`,
  String.raw`(?<image>!?)\[(?<label>[^\[\]\n]+)\]\((?<url>(?:[^()\n]|\([^()\n]*\))*)\)`,
  String.raw`(?<stars>\*{1,3})(?=\S)(?<starText>[^*\n]+)(?<=\S)\k<stars>(?!\*)`,
  String.raw`(?<!\w)(?<underscores>_{1,3})(?=\S)(?<underText>[^_\n]+)(?<=\S)\k<underscores>(?![\w_])`,
].join("|"), "g");
const MARKDOWN_FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const MARKDOWN_HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)/;
const MARKDOWN_LIST = /^ {0,3}(?:[-+*]|(\d{1,9})[.)])[ \t]+(.*)$/;

function markdownElement(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function appendMarkdownText(parent, text) {
  if (text) parent.append(markdownElement("span", text));
}

function appendMarkdownInline(parent, text) {
  let previous = 0;
  for (const match of text.matchAll(MARKDOWN_INLINE)) {
    appendMarkdownText(parent, text.slice(previous, match.index));
    const { escaped, html, code, image, label, url, stars, underscores, starText, underText } = match.groups;
    if (escaped !== undefined || html !== undefined) {
      appendMarkdownText(parent, escaped ?? html);
    } else if (code !== undefined) {
      parent.append(markdownElement("code", code));
    } else if (label !== undefined) {
      appendMarkdownText(parent, image ? match[0] : `${label} (${url})`);
    } else {
      const marker = stars ?? underscores;
      const emphasis = markdownElement(marker.length === 1 ? "em" : "strong");
      const nested = marker.length === 3 ? markdownElement("em") : emphasis;
      appendMarkdownInline(nested, starText ?? underText);
      if (nested !== emphasis) emphasis.append(nested);
      parent.append(emphasis);
    }
    previous = match.index + match[0].length;
  }
  appendMarkdownText(parent, text.slice(previous));
}

function splitMarkdownRow(line) {
  const row = line.trim();
  const pipes = [...row.matchAll(/\\[\\|]|\|/g)].filter((match) => match[0] === "|");
  if (!pipes.length) return null;
  const cells = [];
  let previous = 0;
  for (const { index } of pipes) {
    cells.push(row.slice(previous, index).trim());
    previous = index + 1;
  }
  cells.push(row.slice(previous).trim());
  if (pipes[0].index === 0) cells.shift();
  if (previous === row.length) cells.pop();
  return cells;
}

function markdownTableHeaders(lines, index) {
  if (index + 1 >= lines.length) return null;
  const headers = splitMarkdownRow(lines[index]);
  const divider = splitMarkdownRow(lines[index + 1]);
  if (!headers?.length || divider?.length !== headers.length) return null;
  return divider.every((cell) => /^:?-{3,}:?$/.test(cell)) ? headers : null;
}

function appendMarkdownRow(section, cells, tag) {
  const row = markdownElement("tr");
  for (const value of cells) {
    const cell = markdownElement(tag);
    if (tag === "th") cell.scope = "col";
    appendMarkdownInline(cell, value);
    row.append(cell);
  }
  section.append(row);
}

function renderMarkdown(text) {
  const content = markdownElement("div");
  content.className = "message-text";
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index++;
      continue;
    }
    const fence = MARKDOWN_FENCE.exec(line);
    const heading = MARKDOWN_HEADING.exec(line);
    const item = MARKDOWN_LIST.exec(line);
    if (fence) {
      const code = [];
      const marker = fence[1];
      index++;
      while (index < lines.length) {
        const closing = /^ {0,3}(`+|~+)[ \t]*$/.exec(lines[index]);
        if (closing?.[1].startsWith(marker)) {
          index++;
          break;
        }
        code.push(lines[index++]);
      }
      const pre = markdownElement("pre");
      pre.append(markdownElement("code", code.join("\n")));
      content.append(pre);
    } else if (heading) {
      const h = markdownElement(`h${heading[1].length}`);
      const label = (heading[2] ?? "").replace(/[ \t]+#+[ \t]*$/, "");
      appendMarkdownInline(h, label);
      content.append(h);
      index++;
    } else if (item) {
      const ordered = item[1] !== undefined;
      const list = markdownElement(ordered ? "ol" : "ul");
      if (ordered) list.start = Number(item[1]);
      let next = item;
      while (next && (next[1] !== undefined) === ordered) {
        const li = markdownElement("li");
        appendMarkdownInline(li, next[2]);
        list.append(li);
        next = MARKDOWN_LIST.exec(lines[++index] ?? "");
      }
      content.append(list);
    } else {
      const headers = markdownTableHeaders(lines, index);
      if (headers) {
        const scroll = markdownElement("div");
        scroll.className = "markdown-table";
        const table = markdownElement("table");
        const head = markdownElement("thead");
        const body = markdownElement("tbody");
        appendMarkdownRow(head, headers, "th");
        index += 2;
        while (index < lines.length) {
          const row = splitMarkdownRow(lines[index]);
          if (row?.length !== headers.length) break;
          appendMarkdownRow(body, row, "td");
          index++;
        }
        table.append(head, body);
        scroll.append(table);
        content.append(scroll);
      } else {
        const start = index++;
        while (index < lines.length && lines[index].trim() && !MARKDOWN_FENCE.test(lines[index])
            && !MARKDOWN_HEADING.test(lines[index]) && !MARKDOWN_LIST.test(lines[index])
            && !markdownTableHeaders(lines, index)) {
          index++;
        }
        const paragraph = markdownElement("p");
        appendMarkdownInline(paragraph, lines.slice(start, index).join("\n"));
        content.append(paragraph);
      }
    }
  }
  return content;
}
