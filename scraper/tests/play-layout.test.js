/* Layout contract for the playground reasoning pane.
 *
 * The bug this guards against: a fixed-height, self-scrolling think box clips
 * the token that just arrived, and the reply's text looks cut off mid-stream.
 * The pane must be a block that grows with its content, inside the message.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, "..", "gemini_scraper", "web");
const css = fs.readFileSync(path.join(web, "play.css"), "utf8");
const js = fs.readFileSync(path.join(web, "play.js"), "utf8");

/** Pull one top-level rule body by exact selector. */
function rule(selector) {
  const needle = "\n" + selector + " {";
  const start = css.indexOf(needle);
  assert.notEqual(start, -1, "missing rule: " + selector);
  const open = css.indexOf("{", start);
  const close = css.indexOf("}", open);
  return css.slice(open + 1, close);
}

test("the thinking pane has no fixed height and no nested scrollbar", () => {
  const body = rule(".think");
  assert.doesNotMatch(body, /max-height/, ".think must not cap its height");
  assert.doesNotMatch(body, /overflow-y/, ".think must not scroll internally");
});

test("the thinking text itself never clips", () => {
  const body = rule(".think-body");
  assert.match(body, /max-height:\s*none/);
  assert.match(body, /overflow:\s*visible/);
  assert.match(body, /overflow-wrap:\s*anywhere/);
});

test("the pane can be collapsed without losing the reply", () => {
  assert.match(rule(".think.is-collapsed .think-body"), /display:\s*none/);
  assert.match(js, /classList\.toggle\("is-collapsed"\)/);
});

test("the pane is rendered inside the reply it belongs to", () => {
  assert.match(js, /stack\.append\(thinking\.pane, body\)/);
});

test("a repaint restores the reader's place instead of jumping", () => {
  // The follow decision must be made before the DOM changes, otherwise the
  // transcript is already taller and "am I at the bottom?" answers no.
  assert.match(js, /function repaint\(node, html\) \{\s*const gap = gapFromBottom\(\);/);
  assert.match(js, /if \(following\) pinToBottom\(\);/);
});

/* ------------------------------------------------------------- images ---- */

test("a generated image is a card with pending, loaded and failed states", () => {
  assert.match(rule(".gen-img-link"), /min-height:\s*140px/);
  assert.match(rule(".gen-img-state"), /position:\s*absolute/);
  assert.match(rule(".gen-img.is-loaded img"), /opacity:\s*1/);
  assert.match(rule(".gen-img.is-failed img"), /display:\s*none/);
  assert.match(rule(".gen-img.is-failed .gen-img-state"), /position:\s*static/);
});

test("the image outcome survives a repaint instead of flickering", () => {
  // The reply is re-rendered on every delta; without a per-URL cache the <img>
  // is recreated each time and the broken-image state is lost.
  assert.match(js, /const IMAGE_STATE = new Map\(\)/);
  assert.match(js, /function hydrateImages\(root\)/);
  assert.match(js, /node\.innerHTML = html;\s*hydrateImages\(node\);/);
  // The request is started once per URL, never re-fired by a repaint.
  assert.match(js, /if \(img && !img\.getAttribute\("src"\)\) img\.src = url;/);
  assert.match(js, /if \(known === "failed"\) \{/);
  assert.match(js, /log\.addEventListener\(\s*"load"/);
  assert.match(js, /log\.addEventListener\(\s*"error"/);
});

test("the markdown renderer never nests a figure inside a paragraph", () => {
  const md = fs.readFileSync(path.join(web, "markdown.js"), "utf8");
  assert.match(md, /function splitFigures\(inner\)/);
  assert.match(md, /data-src="/);
});
