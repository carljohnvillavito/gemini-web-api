/* Dashboard — one device key in localStorage, live usage from the instance.
 * Every dynamic value lands via textContent; nothing from the wire is ever
 * parsed as HTML. */
"use strict";

(function () {
  const LS = {
    key: "gwd.key",
    kid: "gwd.kid",
    device: "gwd.device",
    created: "gwd.created",
    ledger: "gwd.ledger",
    prev: "gwd.prev",
    instances: "gwd.instances",
  };

  const $ = (id) => document.getElementById(id);
  const el = {
    dot: $("dot"), dotText: $("dotText"),
    ksStatus: $("ksStatus"), ksKid: $("ksKid"), ksDevice: $("ksDevice"), ksCreated: $("ksCreated"),
    claimForm: $("claimForm"), claimCode: $("claimCode"), lockRow: $("lockRow"),
    claimBtn: $("claimBtn"), claimMsg: $("claimMsg"),
    reveal: $("reveal"), revealKey: $("revealKey"), copyReveal: $("copyReveal"),
    copyKey: $("copyKey"), peekKey: $("peekKey"), wipeKey: $("wipeKey"),
    sReq: $("sReq"), sTok: $("sTok"), sMs: $("sMs"), sErr: $("sErr"), instNote: $("instNote"),
    toolsChips: $("toolsChips"),
    ledgerTotals: $("ledgerTotals"), bars: $("bars"), ledgerSince: $("ledgerSince"),
    recentBody: $("recentBody"), auto: $("auto"), refresh: $("refresh"),
    curlSnippet: $("curlSnippet"), copyCurl: $("copyCurl"),
    urlSnippet: $("urlSnippet"), copyUrl: $("copyUrl"),
  };

  let pollTimer = null;

  // ------------------------------------------------------------- storage

  function lsGet(name) {
    try { return localStorage.getItem(name) || ""; } catch { return ""; }
  }
  function lsSet(name, value) {
    try { localStorage.setItem(name, value); } catch { /* private mode: page still works */ }
  }
  function lsDel(name) {
    try { localStorage.removeItem(name); } catch { /* ignore */ }
  }

  function ensureDevice() {
    let device = lsGet(LS.device);
    if (!device || !/^[A-Za-z0-9_-]{16,64}$/.test(device)) {
      const bytes = new Uint8Array(18);
      crypto.getRandomValues(bytes);
      device = base64url(bytes.buffer);
      lsSet(LS.device, device);
    }
    return device;
  }

  function base64url(buffer) {
    const bytes = new Uint8Array(buffer);
    let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function loadLedger() {
    try { return JSON.parse(lsGet(LS.ledger)) || { days: {}, since: null }; }
    catch { return { days: {}, since: null }; }
  }

  function saveLedger(ledger) {
    lsSet(LS.ledger, JSON.stringify(ledger));
  }

  function dayKey(ts) {
    return new Date(ts * 1000).toISOString().slice(0, 10);
  }

  // ------------------------------------------------------------- helpers

  async function copyText(text, button, label) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.className = "clip-helper";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch { /* clipboard blocked */ }
      ta.remove();
    }
    const old = button.textContent;
    button.textContent = label || "copied";
    setTimeout(() => { button.textContent = old; }, 1400);
  }

  function fmt(n) {
    if (!Number.isFinite(n)) return "0";
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
    return String(n);
  }

  function hhmmss(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
  }

  function setStatus(kind, text) {
    el.dot.className = "status-dot " + kind;
    el.dotText.textContent = text;
  }

  // ---------------------------------------------------------- key state

  function keyState() {
    const key = lsGet(LS.key);
    if (!key) return { state: "none", key: "" };
    return { state: "stored", key, kid: lsGet(LS.kid), created: lsGet(LS.created) };
  }

  function renderKeyState(valid) {
    const s = keyState();
    ensureDevice();
    el.ksDevice.textContent = lsGet(LS.device);

    if (s.state === "none") {
      el.ksStatus.textContent = "no key on this device";
      el.ksStatus.className = "";
      el.ksKid.textContent = "—";
      el.ksCreated.textContent = "—";
      el.copyKey.disabled = true;
      el.peekKey.disabled = true;
      el.wipeKey.disabled = true;
      return;
    }
    el.ksStatus.textContent = valid === false ? "stored · rejected by server" : "stored · ready";
    el.ksStatus.className = valid === false ? "is-bad" : "is-ok";
    el.ksKid.textContent = s.kid || "—";
    el.ksCreated.textContent = s.created || "—";
    el.copyKey.disabled = false;
    el.peekKey.disabled = false;
    el.wipeKey.disabled = false;
  }

  // ------------------------------------------------------------- claim

  // A locked deployment (GEMINI_CLAIM_CODE set) reveals the access-code field;
  // open deployments never ask the user for anything but the click.
  fetch("/health").then((r) => r.json()).then((h) => {
    if (h && h.claim_enabled && !lsGet(LS.key)) $("lockRow").hidden = false;
  }).catch(() => {});

  el.claimForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const device = ensureDevice();
    const code = el.claimCode ? el.claimCode.value.trim() : "";
    el.claimBtn.disabled = true;
    el.claimMsg.className = "claim-msg";
    el.claimMsg.textContent = "minting…";
    try {
      const response = await fetch("/v1/keys/claim", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ code, device }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        el.claimMsg.className = "claim-msg bad";
        el.claimMsg.textContent = (data.error && data.error.message) || `failed (${response.status})`;
        return;
      }
      lsSet(LS.key, data.key);
      lsSet(LS.kid, data.kid);
      lsSet(LS.created, new Date().toISOString().slice(0, 10));
      el.claimMsg.className = "claim-msg ok";
      el.claimMsg.textContent = "done — this is your API key";
      el.claimCode.value = "";
      el.reveal.hidden = false;
      el.revealKey.textContent = data.key;
      renderKeyState(true);
      pollUsage();
      startLive();
    } catch {
      el.claimMsg.className = "claim-msg bad";
      el.claimMsg.textContent = "network error";
    } finally {
      el.claimBtn.disabled = false;
    }
  });

  el.copyReveal.addEventListener("click", () => copyText(el.revealKey.textContent, el.copyReveal));
  el.copyKey.addEventListener("click", () => {
    const s = keyState();
    if (s.key) copyText(s.key, el.copyKey);
  });
  el.peekKey.addEventListener("click", () => {
    const s = keyState();
    el.reveal.hidden = false;
    el.revealKey.textContent = s.key || "";
  });
  el.wipeKey.addEventListener("click", () => {
    if (!window.confirm("Delete the device key from this browser? The server cannot recover it.")) return;
    stopLive();
    [LS.key, LS.kid, LS.created, LS.prev, LS.instances].forEach(lsDel);
    el.reveal.hidden = true;
    el.revealKey.textContent = "";
    renderKeyState(null);
    setStatus("is-wait", "no key");
    renderUsage(null);
  });

  // ------------------------------------------------------------- usage

  function authHeaders() {
    const s = keyState();
    return s.key ? { authorization: "Bearer " + s.key } : {};
  }

  /* Serverless runs a fresh process per cold start and each one keeps its own
     counters, so a single snapshot only ever describes one instance. The
     browser keeps the newest snapshot per instance id and adds them up: the
     totals move as soon as any instance that served traffic answers a poll,
     and they never go backwards. Instances that die before answering a poll
     are invisible -- stated on the page, not hidden. */
  function loadInstances() {
    try { return JSON.parse(lsGet(LS.instances)) || {}; } catch { return {}; }
  }

  function saveInstances(store) {
    lsSet(LS.instances, JSON.stringify(store));
    return store;
  }

  function mergeInstance(payload) {
    const result = window.GWUsage.merge(loadInstances(), payload, Date.now() / 1000);
    if (result.merged) saveInstances(result.store);
    return result.agg;
  }

  function mergeLedger(snapshot) {
    if (!snapshot || snapshot.scope !== "instance") return;
    const ledger = loadLedger();
    const now = Date.now() / 1000;
    const day = dayKey(now);
    if (!ledger.days[day]) ledger.days[day] = { n: 0, t: 0 };
    if (!ledger.since) ledger.since = now;

    const prevRaw = lsGet(LS.prev);
    let prev = null;
    try { prev = prevRaw ? JSON.parse(prevRaw) : null; } catch { prev = null; }

    let dReq = snapshot.requests;
    let dTok = snapshot.tokens;
    if (prev && prev.kid === lsGet(LS.kid) && snapshot.requests >= prev.requests) {
      dReq = snapshot.requests - prev.requests;
      dTok = Math.max(0, snapshot.tokens - prev.tokens);
    }
    lsSet(LS.prev, JSON.stringify({
      kid: lsGet(LS.kid), requests: snapshot.requests, tokens: snapshot.tokens, ts: now,
    }));

    if (dReq > 0 || dTok > 0) {
      ledger.days[day].n += dReq;
      ledger.days[day].t += dTok;
      saveLedger(ledger);
    }
    renderLedger(ledger);
  }

  function renderLedger(ledger) {
    const days = Object.entries(ledger.days).sort(([a], [b]) => (a < b ? -1 : 1));
    let totalN = 0, totalT = 0;
    for (const [, d] of days) { totalN += d.n; totalT += d.t; }
    el.ledgerTotals.textContent = `${fmt(totalN)} requests · ${fmt(totalT)} tokens`;
    el.ledgerSince.textContent = ledger.since
      ? "ledger started " + new Date(ledger.since * 1000).toLocaleDateString()
      : "ledger started —";

    // last 14 days, oldest → newest
    const slice = days.slice(-14);
    el.bars.textContent = "";
    const max = Math.max(1, ...slice.map(([, d]) => d.n));
    for (const [, d] of slice) {
      const bar = document.createElement("i");
      const h = Math.max(6, Math.round((d.n / max) * 100));
      bar.style.height = h + "%";
      if (!d.n) bar.className = "zero";
      el.bars.appendChild(bar);
    }
    if (slice.length < 14) {
      for (let i = slice.length; i < 14; i += 1) {
        const pad = document.createElement("i");
        pad.className = "zero";
        pad.style.height = "6%";
        el.bars.appendChild(pad);
      }
    }
  }

  function chip(label) {
    const span = document.createElement("span");
    span.className = "chip";
    span.textContent = label;
    return span;
  }

  function renderUsage(payload) {
    const valid = payload != null;
    renderKeyState(valid);

    if (!valid) {
      el.sReq.textContent = "0";
      el.sTok.textContent = "0";
      el.sMs.textContent = "0";
      el.sErr.textContent = "0";
      el.toolsChips.hidden = true;
      el.instNote.textContent = keyState().state === "none"
        ? "generate a key to start counting"
        : "no instance has reported this key yet";
      el.urlSnippet.textContent = `${location.origin}/v1/chat?ask=hello&key=<device key>`;
      el.recentBody.textContent = "";
      const row = el.recentBody.insertRow();
      const cell = row.insertCell();
      cell.colSpan = 6;
      cell.className = "dim";
      cell.textContent = keyState().state === "none"
        ? "generate a key to see usage"
        : "no requests yet on any instance this browser has seen";
      renderLedger(loadLedger());
      return;
    }

    const { key } = payload;
    const stats = mergeInstance(payload);

    el.sReq.textContent = fmt(stats.requests);
    el.sTok.textContent = fmt(stats.tokens);
    el.sErr.textContent = fmt(stats.errors);
    el.sMs.textContent = "";
    el.sMs.appendChild(document.createTextNode(String(stats.avg_ms ?? 0)));
    const unit = document.createElement("small");
    unit.textContent = "ms";
    el.sMs.appendChild(unit);

    const inst = stats.instances;
    el.instNote.textContent = inst
      ? `summed across ${inst} server instance${inst === 1 ? "" : "s"} this browser has seen · refreshed ${hhmmss(Date.now() / 1000)}`
      : "waiting for the first instance snapshot";

    const tools = Object.entries(stats.tools || {}).sort(([, a], [, b]) => b - a);
    el.toolsChips.textContent = "";
    el.toolsChips.hidden = tools.length === 0;
    for (const [name, count] of tools) {
      el.toolsChips.appendChild(chip(`${name} ×${count}`));
    }

    el.recentBody.textContent = "";
    const recent = stats.recent || [];
    if (!recent.length) {
      const row = el.recentBody.insertRow();
      const cell = row.insertCell();
      cell.colSpan = 6;
      cell.className = "dim";
      cell.textContent = "no requests yet on any instance this browser has seen";
    }
    for (const item of recent.slice(0, 20)) {
      const row = el.recentBody.insertRow();
      const cells = [
        hhmmss(item.ts), item.path || "", String(item.status ?? ""), String(item.ms ?? ""),
        fmt(item.tokens || 0), item.tools || "—",
      ];
      cells.forEach((text) => row.insertCell().textContent = text);
      const statusCell = row.cells[2];
      statusCell.className = item.status >= 400 ? "s-bad" : "s-ok";
    }

    const s = keyState();
    const shown = s.key ? s.key.slice(0, 14) + "…" : "<device key>";
    el.curlSnippet.textContent =
      `curl "${location.origin}/v1/chat?ask=hello" -H "authorization: Bearer ${shown}"`;
    el.urlSnippet.textContent = `${location.origin}/v1/chat?ask=hello&key=${shown}`;

    mergeLedger(stats);
  }

  /* A held SSE connection pins one instance and pushes its counters every 2s,
     which is what makes the numbers move while a request is still running.
     Polling stays on underneath at a slower cadence so other instances get
     discovered too. EventSource cannot set headers, hence ?key=. */
  let live = null;

  function stopLive() {
    if (live) {
      live.close();
      live = null;
    }
  }

  function startLive() {
    if (!("EventSource" in window)) return false;
    const s = keyState();
    if (s.state === "none" || !s.key) return false;
    stopLive();
    try {
      live = new EventSource("/v1/usage/stream?key=" + encodeURIComponent(s.key));
    } catch {
      live = null;
      return false;
    }
    live.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch { return; }
      renderUsage(data);
      setStatus("is-ok", (data.key && data.key.kind === "master" ? "master key" : "device key") + " · live");
    };
    live.onerror = () => {
      stopLive();
      setStatus("is-wait", "polling");
    };
    return true;
  }

  // Usage changes the moment a request lands on an instance this browser has
  // already seen, so the dashboard polls fast while it is in front of you and
  // backs off when the tab is hidden.
  const POLL_FAST = 8000;
  const POLL_SLOW = 30000;

  function pollDelay() {
    if (live) return POLL_SLOW;
    return document.hidden ? POLL_SLOW : POLL_FAST;
  }

  function schedulePoll() {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = null;
    if (!el.auto.checked) return;
    pollTimer = setTimeout(async () => {
      await pollUsage();
      schedulePoll();
    }, pollDelay());
  }

  async function pollUsage() {
    const s = keyState();
    if (s.state === "none") {
      setStatus("is-wait", "no key");
      renderUsage(null);
      return;
    }
    try {
      const response = await fetch("/v1/usage", {
        headers: Object.assign({ "cache-control": "no-store" }, authHeaders()),
        cache: "no-store",
      });
      if (response.status === 401) {
        setStatus("is-bad", "key rejected");
        renderUsage(null);
        renderKeyState(false);
        return;
      }
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      renderUsage(data);
      const kind = data.key && data.key.kind;
      setStatus("is-ok", kind === "master" ? "master key · live" : "device key · live");
    } catch {
      setStatus("is-bad", "offline");
    }
  }

  el.refresh.addEventListener("click", () => {
    pollUsage();
    schedulePoll();
  });
  el.auto.addEventListener("change", () => {
    if (el.auto.checked) {
      pollUsage();
      schedulePoll();
    } else if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) pollUsage();
    schedulePoll();
  });
  el.copyUrl.addEventListener("click", () => {
    const s = keyState();
    const key = s.key || "<device key>";
    copyText(`${location.origin}/v1/chat?ask=hello&key=${key}`, el.copyUrl);
  });
  el.copyCurl.addEventListener("click", () => {
    const s = keyState();
    const key = s.key || "<device key>";
    copyText(`curl "${location.origin}/v1/chat?ask=hello" -H "authorization: Bearer ${key}"`, el.copyCurl);
  });

  // -------------------------------------------------------------- boot

  ensureDevice();
  renderKeyState(null);
  renderLedger(loadLedger());
  renderUsage(null);
  pollUsage();
  startLive();
  schedulePoll();
})();
