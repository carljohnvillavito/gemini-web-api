/* Playground — streams /v1/stream and renders the contract envelope.
 *
 * Rendering lives in /static/markdown.js (pure string in, string out, so it is
 * unit-tested under node). This file owns the transport, the working
 * indicator, and the small interactive bits inside rendered replies: copying a
 * code block and falling back when a generated image refuses to load.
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

  // Only follow the stream when the reader is already at the bottom; scrolling
  // someone away from what they are reading is the usual chat-UI sin.
  function nearBottom() {
    const box = transcript;
    if (!box) return true;
    return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
  }

  function follow(force) {
    if (!transcript) return;
    if (force || nearBottom()) transcript.scrollTop = transcript.scrollHeight;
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
    "error",
    (event) => {
      const img = event.target;
      if (!img || img.tagName !== "IMG") return;
      const figure = img.closest(".gen-img");
      if (!figure) return;
      const link = document.createElement("a");
      link.className = "img-fallback";
      link.href = img.currentSrc || img.src;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "image link — open in a new tab";
      figure.replaceWith(link);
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
    follow(true);

    const thinkEl = document.createElement("div");
    thinkEl.className = "think";
    log.append(thinkEl);

    const working = workingRow();
    log.append(working);

    const body = addMessage("bot", "");
    const meta = document.createElement("div");
    meta.className = "meta";
    body.after(meta);

    const params = new URLSearchParams({ ask: prompt });
    if (conversation) {
      params.set("id", conversation.id + (conversation.requestId ? ":" + conversation.requestId : ""));
    }
    if (thinkBox && thinkBox.checked) params.set("think", "true");
    const tools = toolsInput ? toolsInput.value.trim() : "";
    if (tools) params.set("tools", tools);

    let answer = "";
    let thoughts = "";
    let painted = 0;
    let frame = 0;

    // Re-rendering the whole reply on every delta is correct but wasteful;
    // one paint per animation frame keeps long answers smooth.
    function paint() {
      frame = 0;
      if (painted === answer.length) return;
      painted = answer.length;
      body.innerHTML = render(answer);
      follow(false);
    }

    function schedule() {
      if (!frame) frame = window.requestAnimationFrame(paint);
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
            thinkEl.classList.add("on");
            thinkEl.textContent = thoughts;
            follow(false);
          }
          if (event.delta) {
            if (working.isConnected) working.remove();
            answer += event.delta;
            schedule();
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
      if (frame) window.cancelAnimationFrame(frame);
      if (working.isConnected) working.remove();
      if (!answer && !body.innerHTML) body.innerHTML = '<div class="err">no reply</div>';
      busy = false;
      controller = null;
      sendBtn.disabled = false;
      sendBtn.textContent = "send";
      promptEl.focus();
      follow(false);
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
