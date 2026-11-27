/* Aggregation contract for dashboard usage across serverless instances. */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "..", "gemini_scraper", "web", "usage-agg.js"), "utf8");
const sandbox = { window: {} };
vm.runInNewContext(source, sandbox);
const gw = sandbox.window.GWUsage;

const payload = (instance, requests, tokens, recent = [], tools = {}) => ({
  instance,
  usage: { requests, tokens, errors: 0, avg_ms: 100, tools, recent, scope: "instance" },
});

test("one instance aggregates to its own numbers", () => {
  const a = gw.merge({}, payload("aa", 3, 30), 100);
  assert.equal(a.agg.requests, 3);
  assert.equal(a.agg.tokens, 30);
  assert.equal(a.agg.instances, 1);
});

test("two instances add up instead of overwriting", () => {
  let store = gw.merge({}, payload("aa", 3, 30), 100).store;
  store = gw.merge(store, payload("bb", 4, 40), 101).store;
  const agg = gw.aggregate(store);
  assert.equal(agg.requests, 7);
  assert.equal(agg.tokens, 70);
  assert.equal(agg.instances, 2);
});

test("a cold start reporting zeros does not erase what was already seen", () => {
  let store = gw.merge({}, payload("aa", 5, 50), 100).store;
  store = gw.merge(store, payload("cc", 0, 0), 101).store;
  assert.equal(gw.aggregate(store).requests, 5);
});

test("re-polling the same instance replaces, never doubles", () => {
  let store = gw.merge({}, payload("aa", 3, 30), 100).store;
  store = gw.merge(store, payload("aa", 5, 55), 101).store;
  assert.equal(gw.aggregate(store).requests, 5);
  assert.equal(gw.aggregate(store).tokens, 55);
});

test("recent rows merge across instances, newest first", () => {
  const row = { ts: 10, path: "/v1/chat", status: 200, ms: 5, tokens: 2, tools: "" };
  let store = gw.merge({}, payload("aa", 1, 2, [row]), 100).store;
  store = gw.merge(store, payload("bb", 1, 2, [{ ...row, ts: 20 }]), 101).store;
  const agg = gw.aggregate(store);
  assert.equal(agg.recent.length, 2);
  assert.equal(agg.recent[0].ts, 20);
});

test("re-polling an instance does not duplicate its rows", () => {
  const row = { ts: 10, path: "/v1/chat", status: 200, ms: 5, tokens: 2, tools: "" };
  let store = gw.merge({}, payload("aa", 1, 2, [row]), 100).store;
  store = gw.merge(store, payload("aa", 1, 2, [row]), 101).store;
  assert.equal(gw.aggregate(store).recent.length, 1);
});

test("tools add up per name", () => {
  let store = gw.merge({}, payload("aa", 1, 1, [], { search: 2 }), 100).store;
  store = gw.merge(store, payload("bb", 1, 1, [], { search: 1, image: 1 }), 101).store;
  const agg = gw.aggregate(store);
  assert.equal(agg.tools.search, 3);
  assert.equal(agg.tools.image, 1);
});

test("the instance store is bounded", () => {
  let store = {};
  for (let i = 0; i < gw.MAX_INSTANCES + 20; i += 1) {
    store = gw.merge(store, payload("i" + i, 1, 1), 1000 + i).store;
  }
  assert.equal(Object.keys(store).length, gw.MAX_INSTANCES);
});

test("a payload without an instance id is ignored", () => {
  const before = gw.merge({}, payload("aa", 2, 2), 100).store;
  const after = gw.merge(before, { usage: { requests: 9, tokens: 9 } }, 101);
  assert.equal(after.merged, false);
  assert.equal(after.agg.requests, 2);
});
