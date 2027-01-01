const assert = require("assert");
const markdown = require("../app/static/ai-markdown.js");

const bold = markdown.renderAiMarkdown("Strefa **41-1MNR** i **3,7 km od obrysu działki w linii prostej**.");
assert.ok(bold.includes("<strong>41-1MNR</strong>"));
assert.ok(bold.includes("<strong>3,7 km od obrysu działki w linii prostej</strong>"));
assert.ok(!bold.includes("**"));

const italic = markdown.renderAiMarkdown("To jest *orientacja*.");
assert.ok(italic.includes("<em>orientacja</em>"));
assert.ok(!italic.includes("*orientacja*"));

const lists = markdown.renderAiMarkdown("Ograniczenia:\n- gaz\n- prąd\n\nKroki:\n1. sprawdź gminę\n2. sprawdź gestora");
assert.ok(lists.includes("<ul><li>gaz</li><li>prąd</li></ul>"));
assert.ok(lists.includes("<ol><li>sprawdź gminę</li><li>sprawdź gestora</li></ol>"));

const paragraphs = markdown.renderAiMarkdown("Pierwszy akapit.\nDruga linia.\n\nDrugi akapit.");
assert.strictEqual(
  paragraphs,
  "<p>Pierwszy akapit.<br>Druga linia.</p><p>Drugi akapit.</p>",
);

const escaped = markdown.renderAiMarkdown('<img src=x onerror=alert(1)> **bezpieczne**');
assert.ok(escaped.includes("&lt;img src=x onerror=alert(1)&gt;"));
assert.ok(escaped.includes("<strong>bezpieczne</strong>"));
assert.ok(!escaped.includes("<img"));

const links = markdown.renderAiMarkdown("Zobacz [gminę](https://example.test) i <a href=\"https://example.test\">link</a>.");
assert.ok(links.includes("[gminę](https://example.test)"));
assert.ok(links.includes("&lt;a href=&quot;https://example.test&quot;&gt;link&lt;/a&gt;"));
assert.ok(!links.includes("<a "));

const inline = markdown.renderAiInline("Filtr **cena** zostaje.");
assert.strictEqual(inline, "Filtr <strong>cena</strong> zostaje.");

console.log("ai-markdown ok");
