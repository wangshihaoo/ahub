// Small dependency-free Markdown renderer with HTML escaping and code copy buttons.

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function renderCodeBlock(language, code) {
  const safeLang = escapeHtml((language || "text").toLowerCase().replace(/[^\w.+#-]/g, "") || "text");
  const safeCode = escapeHtml(code.replace(/\n$/, ""));
  return (
    `<div class="code-block">` +
    `<div class="code-head"><span>${safeLang}</span>` +
    `<button type="button" class="copy-code" title="复制代码">复制</button></div>` +
    `<pre><code>${safeCode}</code></pre></div>`
  );
}

function renderInline(escaped) {
  let value = escaped;
  value = value.replace(
    /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
    (_match, label, url) => {
      const safeUrl = url.replaceAll('"', "%22").replaceAll("'", "%27");
      return `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    },
  );
  value = value.replace(
    /(^|[\s(])((?:https?:\/\/)[^\s<)]+)/g,
    (_match, prefix, url) => `${prefix}<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`,
  );
  value = value.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  value = value.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
  value = value.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  value = value.replace(/(^|[^_])_([^_\n]+)_/g, "$1<em>$2</em>");
  value = value.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
  return value;
}

export function renderMarkdown(source) {
  let text = String(source ?? "").replace(/\r\n?/g, "\n");
  if (!text.trim()) return "";

  const codeBlocks = [];
  const inlineCodes = [];
  text = text.replace(/```([^\n`]*)\n?([\s\S]*?)```/g, (_match, language, code) => {
    const index = codeBlocks.length;
    codeBlocks.push({ language: language.trim(), code });
    return `\n@@AHUB_CB_${index}@@\n`;
  });
  text = text.replace(/`([^`\n]+)`/g, (_match, code) => {
    const index = inlineCodes.length;
    inlineCodes.push(code);
    return `@@AHUB_IC_${index}@@`;
  });
  text = escapeHtml(text);
  text = renderInline(text);
  text = text.replace(/@@AHUB_IC_(\d+)@@/g, (_match, index) => {
    const code = inlineCodes[Number(index)] ?? "";
    return `<code class="inline-code">${escapeHtml(code)}</code>`;
  });

  const blocks = text.split(/\n{2,}/);
  const output = [];
  for (const rawBlock of blocks) {
    const block = rawBlock.trim();
    if (!block) continue;
    const codeOnly = block.match(/^@@AHUB_CB_(\d+)@@$/);
    if (codeOnly) {
      const item = codeBlocks[Number(codeOnly[1])];
      if (item) output.push(renderCodeBlock(item.language, item.code));
      continue;
    }
    const heading = block.match(/^(#{1,6})\s+(.+)$/);
    if (heading && !block.includes("\n")) {
      const level = Math.min(6, heading[1].length);
      output.push(`<h${level}>${heading[2]}</h${level}>`);
      continue;
    }
    if (/^([-*_]\s*){3,}$/.test(block)) {
      output.push("<hr />");
      continue;
    }
    const lines = block.split("\n");
    if (lines.every((line) => /^>\s?/.test(line))) {
      output.push(
        `<blockquote>${lines.map((line) => line.replace(/^>\s?/, "")).join("<br />")}</blockquote>`,
      );
      continue;
    }
    if (lines.every((line) => /^[-*+]\s+/.test(line))) {
      output.push(
        `<ul>${lines.map((line) => `<li>${line.replace(/^[-*+]\s+/, "")}</li>`).join("")}</ul>`,
      );
      continue;
    }
    if (lines.every((line) => /^\d+[.)]\s+/.test(line))) {
      output.push(
        `<ol>${lines.map((line) => `<li>${line.replace(/^\d+[.)]\s+/, "")}</li>`).join("")}</ol>`,
      );
      continue;
    }
    let paragraph = lines.join("<br />");
    paragraph = paragraph.replace(/@@AHUB_CB_(\d+)@@/g, (_match, index) => {
      const item = codeBlocks[Number(index)];
      return item ? renderCodeBlock(item.language, item.code) : "";
    });
    output.push(`<p>${paragraph}</p>`);
  }
  return output.join("\n");
}
