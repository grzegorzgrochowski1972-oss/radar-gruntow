/* Bezpieczny, minimalny markdown dla odpowiedzi AI. Najpierw ucieczka HTML. */

(function (root) {
  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[char]));
  }

  function renderInline(escaped) {
    return String(escaped || "")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  }

  function isUnordered(line) {
    return /^\s*-\s+/.test(line);
  }

  function isOrdered(line) {
    return /^\s*\d+\.\s+/.test(line);
  }

  function renderAiMarkdown(text) {
    const escaped = escapeHtml(text).replace(/\r\n?/g, "\n");
    if (!escaped.trim()) return "";
    const lines = escaped.split("\n");
    const blocks = [];
    let index = 0;
    while (index < lines.length) {
      if (!lines[index].trim()) {
        index += 1;
        continue;
      }
      if (isUnordered(lines[index])) {
        const items = [];
        while (index < lines.length && isUnordered(lines[index])) {
          items.push(`<li>${renderInline(lines[index].replace(/^\s*-\s+/, ""))}</li>`);
          index += 1;
        }
        blocks.push(`<ul>${items.join("")}</ul>`);
        continue;
      }
      if (isOrdered(lines[index])) {
        const items = [];
        while (index < lines.length && isOrdered(lines[index])) {
          items.push(`<li>${renderInline(lines[index].replace(/^\s*\d+\.\s+/, ""))}</li>`);
          index += 1;
        }
        blocks.push(`<ol>${items.join("")}</ol>`);
        continue;
      }
      const paragraph = [];
      while (
        index < lines.length
        && lines[index].trim()
        && !isUnordered(lines[index])
        && !isOrdered(lines[index])
      ) {
        paragraph.push(renderInline(lines[index]));
        index += 1;
      }
      blocks.push(`<p>${paragraph.join("<br>")}</p>`);
    }
    return blocks.join("");
  }

  function renderAiInline(text) {
    const escaped = escapeHtml(text).replace(/\r\n?/g, "\n");
    return renderInline(escaped).replace(/\n/g, "<br>");
  }

  const api = { escapeHtml, renderAiMarkdown, renderAiInline };
  root.RadarMarkdown = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
