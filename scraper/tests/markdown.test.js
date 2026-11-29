/* Renderer contract for the playground markdown.
 *
 * Runs under `node --test`, no DOM: markdown.js is loaded into a bare context
 * and driven as a pure string function. The Python suite shells out to this so
 * the renderer is covered by the same `unittest discover` run as everything
 * else.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "..", "gemini_scraper", "web", "markdown.js"), "utf8");
const sandbox = { window: {} };
vm.runInNewContext(source, sandbox);
const md = sandbox.window.GWMarkdown;

test("escapes raw html", () => {
  assert.equal(md.render("<script>alert(1)</script>"), "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>");
});

test("renders emphasis and inline code", () => {
  assert.equal(md.render("**bold** and *em* and `x<y`"), "<p><strong>bold</strong> and <em>em</em> and <code>x&lt;y</code></p>");
});

test("keeps code spans out of the emphasis pass", () => {
  assert.equal(md.render("`a**b**c`"), "<p><code>a**b**c</code></p>");
});

test("renders links and autolinks bare urls", () => {
  assert.match(md.render("[NASA](https://nasa.gov)"), /<a href="https:\/\/nasa\.gov"/);
  assert.match(md.render("see https://example.com/x"), /<a href="https:\/\/example\.com\/x"/);
});

test("fenced code carries language and a copy button", () => {
  const html = md.render("```python\nprint('hi')\n```");
  assert.match(html, /class="codeblock" data-lang="python"/);
  assert.match(html, /class="codeblock-copy"/);
  assert.match(html, /print\(&#39;hi&#39;\)/);
});

test("an unterminated fence still renders while streaming", () => {
  assert.match(md.render("```js\nconst a = 1"), /<pre><code>const a = 1<\/code><\/pre>/);
});

test("tables, lists and quotes", () => {
  assert.match(md.render("| a | b |\n|---|---|\n| 1 | 2 |"), /<table><thead><tr><th>a<\/th>/);
  assert.match(md.render("- one\n- two\n  - nested"), /<ul><li>one<\/li><li>two<ul><li>nested<\/li><\/ul><\/li><\/ul>/);
  assert.match(md.render("1. one\n2. two"), /<ol><li>one<\/li><li>two<\/li><\/ol>/);
  assert.match(md.render("> quoted"), /<blockquote><p>quoted<\/p><\/blockquote>/);
});

test("task list items become disabled checkboxes", () => {
  assert.match(md.render("- [x] done"), /<input type="checkbox" disabled checked>/);
});

test("tex is reduced to readable text, not left as backslashes", () => {
  const html = md.render("$\\text{CO}_2$ and $10^{-3}$");
  assert.match(html, /<span class="math">CO<sub>2<\/sub><\/span>/);
  assert.doesNotMatch(html, /\\text|\\mathrm/);
});

test("generated images become figures, bare content pointers are dropped", () => {
  const html = md.render(
    "http://googleusercontent.com/image_generation_content/0_1087\n\n![](https://lh3.googleusercontent.com/gg-dl/abc)"
  );
  assert.doesNotMatch(html, /image_generation_content/);
  assert.match(html, /<figure class="gen-img" data-src="https:\/\/lh3\.googleusercontent\.com/);
  assert.match(html, /<a class="gen-img-link" href="https:\/\/lh3\.googleusercontent\.com/);
  assert.match(html, /referrerpolicy="no-referrer"/);
  // The address lives in data-gw-src: the page starts the request, so a
  // repaint cannot re-fetch a link the CDN already refused.
  assert.match(html, /data-gw-src="https:\/\/lh3\.googleusercontent\.com/);
  assert.doesNotMatch(html, /<img src=/);
  assert.doesNotMatch(html, /<p><figure/);
});

test("an image surrounded by prose is not nested inside a paragraph", () => {
  const html = md.render("Here it is:\n\n![](https://lh3.googleusercontent.com/gg-dl/x)\n\nEnjoy.");
  assert.equal(
    html,
    '<p>Here it is:</p>' +
      '<figure class="gen-img" data-src="https://lh3.googleusercontent.com/gg-dl/x">' +
      '<a class="gen-img-link" href="https://lh3.googleusercontent.com/gg-dl/x" target="_blank" rel="noopener noreferrer">' +
      '<img data-gw-src="https://lh3.googleusercontent.com/gg-dl/x" alt="generated image" loading="lazy" ' +
      'referrerpolicy="no-referrer" decoding="async">' +
      '<span class="gen-img-state">loading image…</span></a></figure>' +
      "<p>Enjoy.</p>"
  );
});

test("two images in one reply stay separate blocks", () => {
  const html = md.render("![](https://lh3.googleusercontent.com/a)\n![](https://lh3.googleusercontent.com/b)");
  assert.equal((html.match(/<figure class="gen-img"/g) || []).length, 2);
  assert.doesNotMatch(html, /<p><figure/);
  // siblings, not nesting: no figure opens before the previous one closes
  assert.doesNotMatch(html, /<figure[^>]*>(?:(?!<\/figure>)[\s\S])*<figure/);
  assert.equal((html.match(/<\/figure>/g) || []).length, 2);
});

test("headings demote so a reply never screams", () => {
  assert.equal(md.render("# big"), "<h2>big</h2>");
  assert.equal(md.render("### small"), "<h4>small</h4>");
});

test("streaming prefixes never throw", () => {
  const sample = "**Bold** text\n\n```py\nx = 1\n```\n\n| a |\n|---|\n| 1 |\n\n- item $\\text{H}_2$";
  for (let i = 0; i <= sample.length; i += 1) {
    assert.equal(typeof md.render(sample.slice(0, i)), "string");
  }
});
