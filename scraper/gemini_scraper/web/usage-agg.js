/* Usage aggregation across serverless instances.
 *
 * Every process keeps its own counters, and a cold start begins at zero, so a
 * single `/v1/usage` snapshot only ever describes one instance. The browser
 * remembers the newest snapshot per instance id and sums them: totals move as
 * soon as any instance that served traffic answers a poll, and they never go
 * backwards. An instance that dies before answering a poll is invisible, which
 * is stated on the page rather than hidden.
 *
 * Pure functions, no DOM, so this runs under `node --test` unchanged.
 */
(function (root) {
  "use strict";

  var MAX_INSTANCES = 48;
  var MAX_RECENT = 20;

  function aggregate(store) {
    var out = {
      requests: 0,
      tokens: 0,
      errors: 0,
      avg_ms: 0,
      tools: {},
      recent: [],
      instances: 0,
      scope: "instance",
    };
    var weighted = 0;
    var seen = Object.create(null);
    var rows = [];

    Object.keys(store || {}).forEach(function (id) {
      var item = store[id] || {};
      out.instances += 1;
      out.requests += item.requests || 0;
      out.tokens += item.tokens || 0;
      out.errors += item.errors || 0;
      weighted += (item.avg_ms || 0) * (item.requests || 0);

      Object.keys(item.tools || {}).forEach(function (tool) {
        out.tools[tool] = (out.tools[tool] || 0) + item.tools[tool];
      });

      (item.recent || []).forEach(function (row) {
        var stamp = id + "|" + row.ts + "|" + row.path + "|" + row.status + "|" + row.ms;
        if (seen[stamp]) return;
        seen[stamp] = true;
        rows.push(row);
      });
    });

    out.avg_ms = out.requests ? Math.round((weighted / out.requests) * 10) / 10 : 0;
    rows.sort(function (a, b) { return (b.ts || 0) - (a.ts || 0); });
    out.recent = rows.slice(0, MAX_RECENT);
    return out;
  }

  function bound(store) {
    var ids = Object.keys(store).sort(function (a, b) {
      return (store[b].seen || 0) - (store[a].seen || 0);
    }).slice(0, MAX_INSTANCES);
    var bounded = {};
    ids.forEach(function (id) { bounded[id] = store[id]; });
    return bounded;
  }

  /* Fold one `/v1/usage` payload into the store. Returns the store to persist
   * and the aggregate to render. A payload with no instance id is ignored. */
  function merge(store, payload, now) {
    var stats = (payload && payload.usage) || {};
    var id = (payload && payload.instance) || stats.instance;
    var next = {};
    Object.keys(store || {}).forEach(function (key) { next[key] = store[key]; });
    if (!id) return { store: next, agg: aggregate(next), merged: false };

    next[id] = {
      requests: stats.requests || 0,
      tokens: stats.tokens || 0,
      errors: stats.errors || 0,
      avg_ms: stats.avg_ms || 0,
      tools: stats.tools || {},
      recent: stats.recent || [],
      last_seen: stats.last_seen || null,
      seen: now || Date.now() / 1000,
    };
    var bounded = bound(next);
    return { store: bounded, agg: aggregate(bounded), merged: true };
  }

  root.GWUsage = { MAX_INSTANCES: MAX_INSTANCES, aggregate: aggregate, merge: merge };
})(typeof window !== "undefined" ? window : this);
