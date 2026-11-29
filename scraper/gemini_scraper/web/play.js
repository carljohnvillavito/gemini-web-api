/* Playground — streams /v1/stream and renders the contract envelope.
 *
 * Rendering lives in /static/markdown.js (pure string in, string out, so it is
 * unit-tested under node). This file owns the transport, the working
 * indicator, and the small interactive bits inside rendered replies: copying a
 * code block and falling back when a generated image refuses to load.
 *
 * Two layout rules matter here and both were learned the hard way:
 *  - the scroll position is captured *before* a repaint and restored after it,
 *    because re-rendering makes the transcript taller and a naive
 *    "am I at the bottom?" check then answers no and stops following;
 *  - the reasoning pane grows with its content and lives inside the reply it
 *    belongs to, so it can never spill out of the message box.
 */
(function () {
  "use strict";

  const log = document.getElementById("log");
  const empty = document.getElementById("empty");
  const form = document.getElementById("form");
  const promptEl = document.getElementById("prompt");
  const sendBtn = document.getElementById("send");
  const hint = document.getElementById("hint");
  const dot = document.getElementById("statusDot");
  const statusText = document.getElementById("statusText");
  const thinkBox = document.getElementById("think");
  const toolsInput = document.getElementById("tools");
  const keyInput = document.getElementById("apiKey");
  const transcript = document.getElementById("transcript");

  const render = (source) =>
    window.GWMarkdown ? window.GWMarkdown.render(source) : "<p>" + escapeText(source) + "</p>";

  function escapeText(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  let conversation = null; // { id, requestId }
  let busy = false;
  let controller = null;

  const KEY_STORE = "gemini-web-api:key";
  const FOLLOW_SLACK = 160; // px from the bottom still counts as "at the bottom"

  try {
    // session field wins; fall back to the dashboard's device key
    const saved = sessionStorage.getItem(KEY_STORE) || localStorage.getItem("gwd.key");
    if (saved && keyInput && !keyInput.value) keyInput.value = saved;
  } catch (error) {
    /* storage can be blocked; the field still works for this page */
  }

  if (keyInput) {
    keyInput.addEventListener("change", () => {
      try {
        sessionStorage.setItem(KEY_STORE, keyInput.value.trim());
      } catch (error) {
        /* ignore */
      }
    });
  }

  const authHeaders = () => {
    const key = keyInput ? keyInput.value.trim() : "";
    return key ? { authorization: "Bearer " + key } : {};
  };

  /* --------------------------------------------------------- scrolling ---- */

  function gapFromBottom() {
    if (!transcript) return 0;
    return transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight;
  }

  function pinToBottom() {
    if (transcript) transcript.scrollTop = transcript.scrollHeight;
  }

  // Repaint without stealing the reader's place: if they were at the bottom
  // they stay at the bottom, otherwise the distance from the bottom is kept.
  function repaint(node, html) {
    const gap = gapFromBottom();
    const following = gap <= FOLLOW_SLACK;
    node.innerHTML = html;
    hydrateImages(node);
    if (following) pinToBottom();
    else if (transcript) transcript.scrollTop = transcript.scrollHeight - transcript.clientHeight - gap;
  }

  /* --------------------------------------------------------------- images ---- */

  // A generated image is a URL on Google's CDN that usually refuses a
  // cross-site fetch, and the reply is re-rendered on every delta, which
  // recreates the <img> and restarts the request. So the outcome is remembered
  // per URL and re-applied after each repaint: no flicker, no broken-image
  // icon, no repeated network churn, and a clickable card either way.
  const IMAGE_STATE = new Map();

  function markImage(figure, state) {
    const url = figure.getAttribute("data-src") || "";
    if (url) IMAGE_STATE.set(url, state);
    figure.classList.toggle("is-loaded", state === "loaded");
    figure.classList.toggle("is-failed", state === "failed");
    const badge = figure.querySelector(".gen-img-state");
    if (badge) {
      badge.textContent =
        state === "failed"
          ? "CDN refused the fetch — open in a new tab"
          : state === "loaded"
            ? ""
            : "loading image…";
    }
  }

  function hydrateImages(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("figure.gen-img").forEach((figure) => {
      const url = figure.getAttribute("data-src") || "";
      const img = figure.querySelector("img");
      const known = IMAGE_STATE.get(url);

      if (known === "failed") {
        markImage(figure, "failed");
        return;
      }

      // The request is started here, once per URL, and never again after a
      // refusal: the markup carries the address in data-gw-src precisely so a
      // repaint cannot re-fetch a link the CDN already rejected.
      if (img && !img.getAttribute("src")) img.src = url;

      if (known === "loaded" || (img && img.complete && img.naturalWidth > 0)) {
        markImage(figure, "loaded");
      }
    });
  }

  /* ------------------------------------------------------------ working ---- */

  function workingRow() {
    const row = document.createElement("div");
    row.className = "msg bot working";
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = "gemini";
    const body = document.createElement("div");
    body.className = "body";
    body.innerHTML =
      '<span class="working-text">Working' +
      '<span class="working-dots" aria-hidden="true"><i></i><i></i><i></i></span>' +
      "</span>";
    row.append(who, body);
    row.setAttribute("role", "status");
    row.setAttribute("aria-live", "polite");
    return row;
  }

  /* ------------------------------------------------------------ thinking ---- */

  // A reasoning pane that expands as tokens arrive. It is a block inside the
  // reply, not a floating panel: no fixed height, no nested scrollbar, so text
  // can never be clipped by a box that is smaller than its contents.
  function thinkingPane() {
    const pane = document.createElement("div");
    pane.className = "think";

    const head = document.createElement("div");
    head.className = "think-head";

    const label = document.createElement("span");
    label.className = "think-label";
    label.textContent = "thinking";

    const count = document.createElement("span");
    count.className = "think-count";
    count.textContent = "0 chars";

    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "think-toggle";
    toggle.textContent = "hide";
    toggle.setAttribute("aria-expanded", "true");

    toggle.addEventListener("click", () => {
      const collapsed = pane.classList.toggle("is-collapsed");
      toggle.textContent = collapsed ? "show" : "hide";
      toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    });

    head.append(label, count, toggle);

    const body = document.createElement("div");
    body.className = "think-body";

    pane.append(head, body);
    return { pane, body, count };
  }

  /* ------------------------------------------------------------- render ---- */

  function addMessage(role, text) {
    const row = document.createElement("div");
    row.className = "msg " + role;
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = role === "user" ? "you" : "gemini";
    const body = document.createElement("div");
    body.className = "body";
    if (role === "user") body.textContent = text;
    else body.innerHTML = render(text);
    row.append(who, body);
    log.append(row);
    return body;
  }

  // One listener for every reply, current and future: copy buttons and image
  // fallbacks are created by the markdown renderer, not bound per element.
  log.addEventListener("click", async (event) => {
    const button = event.target.closest(".codeblock-copy");
    if (!button) return;
    const block = button.closest(".codeblock");
    const code = block && block.querySelector("pre code");
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code.textContent);
      button.textContent = "copied";
    } catch (error) {
      button.textContent = "select it";
    }
    window.setTimeout(() => {
      button.textContent = "copy";
    }, 1600);
  });

  log.addEventListener(
    "load",
    (event) => {
      const img = event.target;
      if (!img || img.tagName !== "IMG") return;
      const figure = img.closest(".gen-img");
      if (figure) markImage(figure, "loaded");
    },
    true
  );

  log.addEventListener(
    "error",
    (event) => {
      const img = event.target;
      if (!img || img.tagName !== "IMG") return;
      const figure = img.closest(".gen-img");
      if (figure) markImage(figure, "failed");
    },
    true
  );

  function setHint() {
    if (!hint) return;
    const id = conversation ? conversation.id : null;
    hint.textContent = "conversation: " + (id || "—");
  }

  async function pollHealth() {
    if (!dot) return;
    try {
      const response = await fetch("/health", { headers: { accept: "application/json" } });
      const data = await response.json();
      const ready = Boolean(data.cookies_configured);
      dot.className = "status-dot " + (ready ? "is-ok" : "is-bad");
      if (statusText) {
        const gate = data.key_required ? "keyed" : "open";
        statusText.textContent = (ready ? "cookies ok" : "no cookies") + " · " + gate;
      }
    } catch (error) {
      dot.className = "status-dot is-bad";
      if (statusText) statusText.textContent = "engine unreachable";
    }
  }

  async function ask(prompt) {
    if (busy || !prompt.trim()) return;
    busy = true;
    sendBtn.disabled = true;
    sendBtn.textContent = "working…";
    if (empty) empty.hidden = true;
    addMessage("user", prompt);
    pinToBottom();

    const working = workingRow();
    log.append(working);

    // The reply is one message: reasoning on top, answer underneath, both in
    // the same column so neither can drift outside the bubble.
    const row = document.createElement("div");
    row.className = "msg bot";
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = "gemini";

    const stack = document.createElement("div");
    stack.className = "body";

    const thinking = thinkingPane();
    thinking.pane.hidden = true;

    const body = document.createElement("div");
    body.className = "answer";

    stack.append(thinking.pane, body);
    row.append(who, stack);
    log.append(row);
    pinToBottom();

    const meta = document.createElement("div");
    meta.className = "meta";
    row.after(meta);

    const params = new URLSearchParams({ ask: prompt });
    if (conversation) {
      params.set("id", conversation.id + (conversation.requestId ? ":" + conversation.requestId : ""));
    }
    if (thinkBox && thinkBox.checked) params.set("think", "true");
    const tools = toolsInput ? toolsInput.value.trim() : "";
    if (tools) params.set("tools", tools);

    let answer = "";
    let thoughts = "";
    let paintedAnswer = 0;
    let paintedThoughts = 0;
    let answerFrame = 0;
    let thinkFrame = 0;

    function paintAnswer() {
      answerFrame = 0;
      if (paintedAnswer === answer.length) return;
      paintedAnswer = answer.length;
      repaint(body, render(answer));
    }

    function paintThinking() {
      thinkFrame = 0;
      if (paintedThoughts === thoughts.length) return;
      paintedThoughts = thoughts.length;
      const following = gapFromBottom() <= FOLLOW_SLACK;
      thinking.body.textContent = thoughts;
      thinking.count.textContent = thoughts.length.toLocaleString() + " chars";
      if (following) pinToBottom();
    }

    controller = new AbortController();

    try {
      const response = await fetch("/v1/stream?" + params.toString(), {
        headers: Object.assign({ accept: "text/event-stream" }, authHeaders()),
        signal: controller.signal,
      });

      if (!response.ok || !response.body) {
        const text = await response.text();
        let message = "HTTP " + response.status;
        try {
          const payload = JSON.parse(text);
          message = (payload.error && payload.error.message) || message;
        } catch (error) {
          /* not JSON */
        }
        if (response.status === 401) message += " — set the api key field above";
        throw new Error(message);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index;
        while ((index = buffer.indexOf("\n\n")) !== -1) {
          const chunk = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          const line = chunk.split("\n").find((entry) => entry.startsWith("data: "));
          if (!line) continue;
          const raw = line.slice(6);
          if (raw === "[DONE]") continue;

          let event;
          try {
            event = JSON.parse(raw);
          } catch (error) {
            continue;
          }

          if (event.thinking_delta) {
            thoughts += event.thinking_delta;
            if (thinking.pane.hidden) thinking.pane.hidden = false;
            if (!thinkFrame) thinkFrame = window.requestAnimationFrame(paintThinking);
          }
          if (event.delta) {
            if (working.isConnected) working.remove();
            answer += event.delta;
            if (!answerFrame) answerFrame = window.requestAnimationFrame(paintAnswer);
          }
          if (event.event === "done") {
            if (event.conversationId) {
              conversation = { id: event.conversationId, requestId: event.requestId || null };
            }
            const bits = [answer.length + " chars"];
            if (event.tokens) bits.push("~" + event.tokens + " tok");
            if (event.chunks) bits.push(event.chunks + " chunks");
            meta.textContent = bits.join(" · ");
            setHint();
          }
          if (event.event === "error" || event.error) {
            const message = event.message || (event.error && event.error.message) || "upstream error";
            body.innerHTML = render(answer) + '<div class="err">' + escapeText(message) + "</div>";
          }
        }
      }

      if (!answer) {
        body.innerHTML = '<div class="err">empty reply — check the engine log</div>';
      }
    } catch (error) {
      if (error.name === "AbortError") {
        body.innerHTML = render(answer) + '<div class="err">stopped</div>';
      } else {
        body.innerHTML = render(answer) + '<div class="err">' + escapeText(String(error.message || error)) + "</div>";
      }
    } finally {
      if (answerFrame) window.cancelAnimationFrame(answerFrame);
      if (thinkFrame) window.cancelAnimationFrame(thinkFrame);
      // Flush whatever the last frame did not get to.
      if (paintedAnswer !== answer.length) paintAnswer();
      if (thoughts && paintedThoughts !== thoughts.length) paintThinking();
      if (working.isConnected) working.remove();
      if (!answer && !body.innerHTML) body.innerHTML = '<div class="err">no reply</div>';
      busy = false;
      controller = null;
      sendBtn.disabled = false;
      sendBtn.textContent = "send";
      promptEl.focus();
      if (gapFromBottom() <= FOLLOW_SLACK) pinToBottom();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const prompt = promptEl.value;
    promptEl.value = "";
    promptEl.style.height = "auto";
    ask(prompt);
  });

  promptEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  promptEl.addEventListener("input", () => {
    promptEl.style.height = "auto";
    promptEl.style.height = Math.min(promptEl.scrollHeight, 200) + "px";
  });

  document.getElementById("newChat").addEventListener("click", () => {
    if (controller) controller.abort();
    conversation = null;
    log.innerHTML = "";
    if (empty) empty.hidden = false;
    setHint();
  });

  pollHealth();
  window.setInterval(pollHealth, 20000);
  setHint();
  promptEl.focus();
})();
