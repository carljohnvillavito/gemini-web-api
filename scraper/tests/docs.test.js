/* The URL-credential form must be documented everywhere a user looks.
 *
 * This is a documentation contract, not a style check: a feature nobody can
 * find is a feature that does not exist.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.join(here, "..", "..");
const read = (...parts) => fs.readFileSync(path.join(repo, ...parts), "utf8");

const readme = read("README.md");
const landing = read("scraper", "gemini_scraper", "web", "index.html");
const dashboard = read("scraper", "gemini_scraper", "web", "dashboard.html");

test("README documents the key in the URL", () => {
  assert.match(readme, /### Authentication/);
  assert.match(readme, /\?key=/);
  assert.match(readme, /&api_key=/);
  assert.match(readme, /GET and HEAD only/);
  assert.match(readme, /\/v1\/chat\?ask=hello&key=/);
});

test("the landing page documents the key in the URL", () => {
  assert.match(landing, /<h3>Authentication<\/h3>/);
  assert.match(landing, /\?key=gk1/);
  assert.match(landing, /api_key/);
  assert.match(landing, /EventSource/);
  assert.match(landing, /v1\/usage\?key=/);
});

test("the dashboard shows a URL snippet next to the key", () => {
  assert.match(dashboard, /id="urlSnippet"/);
  assert.match(dashboard, /id="copyUrl"/);
  assert.match(dashboard, /key can ride in the URL/);
});

test("the docs state the header takes precedence", () => {
  assert.match(readme, /header wins/i);
  assert.match(landing, /header always wins/i);
});
