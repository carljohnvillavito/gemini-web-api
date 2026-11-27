/* Playground — streams /v1/stream and renders the contract envelope. */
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

  let conversation = null; // { id, requestId }
  let busy = false;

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

  const esc = (text) =>
    text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

  function inline(text) {
    return esc(text)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/!\[[^\]]*\]\((https?:[^)]+)\)/g, '<img src="$1" alt="generated image" loading="lazy">')
      .replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  }

  function renderMarkdown(source) {
    const blocks = source.split(/```/);
    let html = "";
    blocks.forEach((block, index) => {
      if (index % 2 === 1) {
        const newline = block.indexOf("\n");
        const body = newline === -1 ? "" : block.slice(newline + 1);
        html += "<pre><code>" + esc(body.replace(/\n$/, "")) + "</code></pre>";
        return;
      }
      html += block
        .split(/\n{2,}/)
        .map((paragraph) => {
          const text = paragraph.trim();
          if (!text) return "";
          if (/^#{1,6}\s/.test(text)) {
            const level = text.match(/^#+/)[0].length;
            const tag = level <= 2 ? "h2" : "h3";
            return "<" + tag + ">" + inline(text.replace(/^#+\s*/, "")) + "</" + tag + ">";
          }
          if (/^[-*]\s/m.test(text) && text.split("\n").every((line) => /^[-*]\s/.test(line.trim()) || !line.trim())) {
            const items = text
              .split("\n")
              .filter((line) => line.trim())
              .map((line) => "<li>" + inline(line.replace(/^\s*[-*]\s*/, "")) + "</li>");
            return "<ul>" + items.join("") + "</ul>";
          }
          if (/^\d+\.\s/m.test(text) && text.split("\n").every((line) => /^\d+\.\s/.test(line.trim()) || !line.trim())) {
            const items = text
              .split("\n")
              .filter((line) => line.trim())
              .map((line) => "<li>" + inline(line.replace(/^\s*\d+\.\s*/, "")) + "</li>");
            return "<ol>" + items.join("") + "</ol>";
          }
          return "<p>" + inline(text).replace(/\n/g, "<br>") + "</p>";
        })
        .join("");
    });
    return html;
  }

  function addMessage(role, text) {
    const row = document.createElement("div");
    row.className = "msg " + role;
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = role === "user" ? "you" : "gemini";
    const body = document.createElement("div");
    body.className = "body";
    if (role === "user") body.textContent = text;
    else body.innerHTML = renderMarkdown(text);
    row.append(who, body);
    log.append(row);
    transcript.scrollTop = transcript.scrollHeight;
    return body;
  }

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
    if (empty) empty.hidden = true;
    addMessage("user", prompt);

    const thinkEl = document.createElement("div");
    thinkEl.className = "think";
    log.append(thinkEl);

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

    try {
      const response = await fetch("/v1/stream?" + params.toString(), {
        headers: Object.assign({ accept: "text/event-stream" }, authHeaders()),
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
          const frame = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          const line = frame.split("\n").find((entry) => entry.startsWith("data: "));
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
            transcript.scrollTop = transcript.scrollHeight;
          }
          if (event.delta) {
            answer += event.delta;
            body.innerHTML = renderMarkdown(answer);
            transcript.scrollTop = transcript.scrollHeight;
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
            body.innerHTML = renderMarkdown(answer) + '<div class="err">' + esc(message) + "</div>";
          }
        }
      }

      if (!answer) {
        body.innerHTML = '<div class="err">empty reply — check the engine log</div>';
      }
    } catch (error) {
      body.innerHTML += '<div class="err">' + esc(String(error.message || error)) + "</div>";
    } finally {
      busy = false;
      sendBtn.disabled = false;
      promptEl.focus();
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
