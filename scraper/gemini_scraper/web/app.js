/* gemini-web-api — landing page behaviour.
   No dependencies, no inline handlers: nav, scrollspy, tabs, copy, health, builder. */
(function () {
  "use strict";

  /* ------------------------------------------------------------------ nav */

  const nav = document.getElementById("nav");
  const navToggle = document.getElementById("navToggle");

  if (nav && navToggle) {
    const setNav = (open) => {
      nav.classList.toggle("is-open", open);
      navToggle.setAttribute("aria-expanded", String(open));
    };

    navToggle.addEventListener("click", () => {
      setNav(navToggle.getAttribute("aria-expanded") !== "true");
    });

    nav.addEventListener("click", (event) => {
      if (event.target.closest("a")) setNav(false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") setNav(false);
    });
  }

  /* -------------------------------------------------------------- scrollspy */

  const links = Array.from(document.querySelectorAll(".nav a[href^='#']"));
  const sections = links
    .map((link) => document.querySelector(link.getAttribute("href")))
    .filter(Boolean);

  if ("IntersectionObserver" in window && sections.length) {
    const visible = new Set();
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) visible.add(entry.target.id);
          else visible.delete(entry.target.id);
        });
        let current = sections[0].id;
        sections.forEach((section) => {
          if (visible.has(section.id)) current = section.id;
        });
        links.forEach((link) => {
          link.setAttribute(
            "aria-current",
            link.getAttribute("href") === "#" + current ? "true" : "false"
          );
        });
      },
      { rootMargin: "-30% 0px -55% 0px", threshold: 0 }
    );
    sections.forEach((section) => observer.observe(section));
  }

  /* ------------------------------------------------------------------ tabs */

  document.querySelectorAll(".tabs[role='tablist']").forEach((tablist) => {
    const tabs = Array.from(tablist.querySelectorAll("[role='tab']"));
    const panels = tabs
      .map((tab) => document.getElementById(tab.getAttribute("aria-controls")))
      .filter(Boolean);

    const select = (index) => {
      tabs.forEach((tab, i) => {
        const active = i === index;
        tab.setAttribute("aria-selected", String(active));
        tab.tabIndex = active ? 0 : -1;
        if (panels[i]) panels[i].hidden = !active;
      });
    };

    tabs.forEach((tab, index) => {
      tab.addEventListener("click", () => select(index));
      tab.addEventListener("keydown", (event) => {
        const keys = ["ArrowRight", "ArrowLeft", "Home", "End"];
        if (!keys.includes(event.key)) return;
        event.preventDefault();
        let next = index;
        if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
        if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
        if (event.key === "Home") next = 0;
        if (event.key === "End") next = tabs.length - 1;
        select(next);
        tabs[next].focus();
      });
    });

    select(Math.max(0, tabs.findIndex((tab) => tab.getAttribute("aria-selected") === "true")));
  });

  /* ------------------------------------------------------------------ copy */

  const copyText = async (text) => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    const helper = document.createElement("textarea");
    helper.value = text;
    helper.setAttribute("readonly", "");
    helper.className = "clip-helper";
    document.body.appendChild(helper);
    helper.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (error) {
      ok = false;
    }
    document.body.removeChild(helper);
    return ok;
  };

  document.querySelectorAll("[data-copy]").forEach((button) => {
    const label = button.querySelector("span");
    const original = label ? label.textContent : "";
    button.addEventListener("click", async () => {
      const target = document.querySelector(button.getAttribute("data-copy"));
      if (!target) return;
      const ok = await copyText(target.textContent || "");
      if (!label) return;
      label.textContent = ok ? "copied" : "failed";
      button.classList.toggle("is-done", ok);
      window.setTimeout(() => {
        label.textContent = original;
        button.classList.remove("is-done");
      }, 1400);
    });
  });

  /* ---------------------------------------------------------------- health */

  const dot = document.getElementById("statusDot");
  const text = document.getElementById("statusText");
  const cookies = document.getElementById("statusCookies");
  const gate = document.getElementById("statusGate");
  const ping = document.getElementById("statusPing");

  const paint = (state, detail) => {
    if (!dot) return;
    dot.className = "status-dot " + state;
    if (text) text.textContent = detail;
  };

  async function pollHealth() {
    if (!text) return;
    const started = performance.now();
    try {
      const response = await fetch("/health", { headers: { accept: "application/json" } });
      const elapsed = Math.round(performance.now() - started);
      if (!response.ok) {
        paint("is-bad", "engine answered " + response.status);
        return;
      }
      const data = await response.json();
      const ready = Boolean(data.cookies_configured);
      paint(ready ? "is-ok" : "is-bad", ready ? "engine online" : "no session jar");
      if (cookies) cookies.textContent = ready ? "loaded" : "missing";
      if (gate) gate.textContent = data.key_required ? "required" : "open";
      if (ping) ping.textContent = elapsed + " ms";
    } catch (error) {
      paint("is-bad", "engine unreachable");
      if (cookies) cookies.textContent = "—";
      if (gate) gate.textContent = "—";
      if (ping) ping.textContent = "—";
    }
  }

  if (dot) {
    pollHealth();
    window.setInterval(pollHealth, 20000);
  }

  /* --------------------------------------------------------------- builder */

  const form = document.getElementById("builderForm");
  const output = document.getElementById("code-builder");

  const shellValue = (value) =>
    value.replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\$/g, "\\$").replace(/`/g, "\\`");

  const readBuilder = () => {
    const ask = document.getElementById("bAsk");
    const system = document.getElementById("bSystem");
    const id = document.getElementById("bId");
    const tools = [
      ["bSearch", "search"],
      ["bImage", "image"],
      ["bCanvas", "canvas"],
      ["bDeep", "deepsearch"],
    ]
      .filter(([elementId]) => {
        const element = document.getElementById(elementId);
        return element && element.checked;
      })
      .map(([, name]) => name);
    const think = document.getElementById("bThink");
    return {
      ask: ask ? ask.value.trim() || "ping" : "ping",
      system: system ? system.value.trim() : "",
      id: id ? id.value.trim() : "",
      tools,
      think: Boolean(think && think.checked),
    };
  };

  const renderBuilder = () => {
    if (!output) return;
    const state = readBuilder();
    const lines = [
      'curl -sG "https://bilyabits-gemini.vercel.app/v1/chat" \\',
      '  -H "authorization: Bearer $GEMINI_API_KEY" \\',
      '  --data-urlencode "ask=' + shellValue(state.ask) + '" \\',
    ];
    if (state.system) {
      lines.push('  --data-urlencode "system=' + shellValue(state.system) + '" \\');
    }
    if (state.id) {
      lines.push('  --data-urlencode "id=' + shellValue(state.id) + '" \\');
    }
    if (state.tools.length) {
      lines.push('  --data-urlencode "tools=' + state.tools.join(",") + '" \\');
    }
    if (state.think) {
      lines.push('  --data-urlencode "think=true" \\');
    }
    lines[lines.length - 1] = lines[lines.length - 1].replace(/ \\$/, "");
    output.textContent = lines.join("\n");
  };

  if (form && output) {
    form.addEventListener("input", renderBuilder);
    form.addEventListener("change", renderBuilder);
    form.addEventListener("submit", (event) => event.preventDefault());
    renderBuilder();
  }
})();
