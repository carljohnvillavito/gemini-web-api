/* Markdown → HTML for the playground.
 *
 * Pure string in, string out, so the same code runs in the browser and under
 * `node --test` with no DOM. Escaping happens first and every inline construct
 * is stashed behind a sentinel before the next pass, which is what keeps
 * generated code samples and URLs from being reformatted by the emphasis rules.
 *
 * Streaming-safe: an unterminated fence still renders as a code block, a
 * half-written table renders as rows, and partial emphasis simply doesn't
 * match yet.
 */
(function (root) {
  "use strict";

  var ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (ch) { return ESC[ch]; });
  }

  /* ------------------------------------------------------------ math ---- */

  function mathToHtml(tex) {
    var out = String(tex)
      .replace(/\\(?:text|mathrm|mathbf|mathit|operatorname)\{([^{}]*)\}/g, "$1")
      .replace(/\\(?:left|right|,|;|!|quad|qquad)/g, " ")
      .replace(/\\times/g, "×")
      .replace(/\\cdot/g, "·")
      .replace(/\\rightarrow|\\to/g, "→")
      .replace(/\\approx/g, "≈")
      .replace(/\\pm/g, "±")
      .replace(/\\%/g, "%")
      .replace(/\\([A-Za-z]+)/g, "$1")
      .replace(/\s+/g, " ")
      .trim();
    out = out.replace(/_\{([^{}]+)\}|_([A-Za-z0-9+\-])/g, "<sub>$1$2</sub>");
    out = out.replace(/\^\{([^{}]+)\}|\^([A-Za-z0-9+\-])/g, "<sup>$1$2</sup>");
    return out;
  }

  /* ---------------------------------------------------------- inline ---- */

  function shortenUrl(url) {
    var clean = url.replace(/^https?:\/\//, "").replace(/\/$/, "");
    return clean.length > 48 ? clean.slice(0, 45) + "…" : clean;
  }

  function inline(text) {
    var stash = [];
    function keep(html) {
      stash.push(html);
      return "\u0000" + (stash.length - 1) + "\u0000";
    }

    var out = escapeHtml(text);

    out = out.replace(/`([^`\n]+)`/g, function (_, code) {
      return keep("<code>" + code + "</code>");
    });

    out = out.replace(/!\[([^\]]*)\]\((https?:\/\/[^\s)]+)\)/g, function (_, alt, url) {
      // A card, not a bare <img>: the CDN link usually refuses a cross-site
      // fetch, so the element carries its own pending / loaded / failed state
      // and the URL stays clickable either way. data-src lets the page
      // re-apply that state after a repaint without re-fetching anything.
      return keep(
        '<figure class="gen-img" data-src="' + url + '">' +
        '<a class="gen-img-link" href="' + url + '" target="_blank" rel="noopener noreferrer">' +
        // No src on purpose: the page assigns it once per URL, so a reply
        // that repaints on every delta cannot fire the same 403 twenty times.
        '<img data-gw-src="' + url + '" alt="' + (alt || "generated image") + '" loading="lazy" ' +
        'referrerpolicy="no-referrer" decoding="async">' +
        '<span class="gen-img-state">loading image…</span>' +
        "</a>" +
        (alt ? "<figcaption>" + alt + "</figcaption>" : "") +
        "</figure>"
      );
    });

    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, function (_, label, url) {
      return keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + label + "</a>");
    });

    out = out.replace(/(^|[\s(])(https?:\/\/[^\s<>\u0000]+)/g, function (match, pre, url) {
      return pre + keep(
        '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + shortenUrl(url) + "</a>"
      );
    });

    out = out.replace(/\$\$([^$\n]+)\$\$/g, function (_, tex) {
      return keep('<span class="math block">' + mathToHtml(tex) + "</span>");
    });
    out = out.replace(/\$([^$\n]+)\$/g, function (_, tex) {
      return keep('<span class="math">' + mathToHtml(tex) + "</span>");
    });

    out = out
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/__([^_\n]+)__/g, "<strong>$1</strong>")
      .replace(/(^|[^\w*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(/~~([^~\n]+)~~/g, "<del>$1</del>");

    return out.replace(/\u0000(\d+)\u0000/g, function (_, index) {
      return stash[Number(index)];
    });
  }

  /* ----------------------------------------------------------- blocks ---- */

  var FENCE = /^\s*```+\s*([\w+#.-]*)\s*$/;
  var LIST_ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;

  function codeBlock(code, lang) {
    var label = lang || "text";
    return (
      '<div class="codeblock" data-lang="' + label + '">' +
      '<div class="codeblock-bar"><span class="codeblock-lang">' + escapeHtml(label) + "</span>" +
      '<button class="codeblock-copy" type="button">copy</button></div>' +
      "<pre><code>" + escapeHtml(code) + "</code></pre></div>"
    );
  }

  function splitRow(line) {
    var trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
    return trimmed.split("|").map(function (cell) { return cell.trim(); });
  }

  function isDivider(line) {
    return /^\s*\|?[\s:-]*-[\s:|-]*\|?\s*$/.test(line) && line.indexOf("-") !== -1;
  }

  function renderTable(lines, start) {
    var head = splitRow(lines[start]);
    var align = splitRow(lines[start + 1]).map(function (cell) {
      if (/^:-+:$/.test(cell)) return "center";
      if (/^:-+$/.test(cell)) return "left";
      if (/^-+:$/.test(cell)) return "right";
      return "";
    });
    var html = '<div class="table-wrap"><table><thead><tr>';
    head.forEach(function (cell, index) {
      html += '<th' + (align[index] ? ' class="ta-' + align[index] + '"' : "") + ">" + inline(cell) + "</th>";
    });
    html += "</tr></thead><tbody>";
    var i = start + 2;
    while (i < lines.length && lines[i].trim() && lines[i].indexOf("|") !== -1) {
      html += "<tr>";
      splitRow(lines[i]).forEach(function (cell, index) {
        html += "<td" + (align[index] ? ' class="ta-' + align[index] + '"' : "") + ">" + inline(cell) + "</td>";
      });
      html += "</tr>";
      i += 1;
    }
    return { html: html + "</tbody></table></div>", next: i };
  }

  function renderList(lines, start) {
    var first = lines[start].match(LIST_ITEM);
    var baseIndent = first[1].length;
    var ordered = /\d/.test(first[2]);
    var items = [];
    var i = start;

    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) {
        var lookahead = i + 1;
        while (lookahead < lines.length && !lines[lookahead].trim()) lookahead += 1;
        var nextMatch = lookahead < lines.length && lines[lookahead].match(LIST_ITEM);
        if (nextMatch && nextMatch[1].length >= baseIndent) { i = lookahead; continue; }
        break;
      }
      var match = line.match(LIST_ITEM);
      if (!match || match[1].length < baseIndent) break;
      if (match[1].length > baseIndent && items.length) {
        var sub = renderList(lines, i);
        items[items.length - 1].children = sub.html;
        i = sub.next;
        continue;
      }
      items.push({ text: match[3], children: "" });
      i += 1;
    }

    var tag = ordered ? "ol" : "ul";
    var html = "<" + tag + ">";
    items.forEach(function (item) {
      var text = item.text;
      var checkbox = "";
      var task = text.match(/^\[( |x|X)\]\s+(.*)$/);
      if (task) {
        checkbox = '<input type="checkbox" disabled' + (task[1].toLowerCase() === "x" ? " checked" : "") + "> ";
        text = task[2];
      }
      html += "<li>" + checkbox + inline(text) + item.children + "</li>";
    });
    return { html: html + "</" + tag + ">", next: i };
  }

  function renderBlocks(source) {
    var lines = source.replace(/\r\n?/g, "\n").split("\n");
    var html = "";
    var i = 0;

    while (i < lines.length) {
      var line = lines[i];

      if (!line.trim()) { i += 1; continue; }

      var fence = line.match(FENCE);
      if (fence) {
        var lang = fence[1] || "text";
        var body = [];
        i += 1;
        while (i < lines.length && !/^\s*```+\s*$/.test(lines[i])) { body.push(lines[i]); i += 1; }
        if (i < lines.length) i += 1; // closing fence, or EOF mid-stream
        html += codeBlock(body.join("\n"), lang);
        continue;
      }

      var heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        var level = Math.min(heading[1].length + 1, 5); // h1 in a chat reply is too loud
        html += "<h" + level + ">" + inline(heading[2]) + "</h" + level + ">";
        i += 1;
        continue;
      }

      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { html += "<hr>"; i += 1; continue; }

      if (line.indexOf("|") !== -1 && i + 1 < lines.length && isDivider(lines[i + 1])) {
        var table = renderTable(lines, i);
        html += table.html;
        i = table.next;
        continue;
      }

      if (/^\s*>/.test(line)) {
        var quoted = [];
        while (i < lines.length && (/^\s*>/.test(lines[i]) || !lines[i].trim())) {
          quoted.push(lines[i].replace(/^\s*>\s?/, ""));
          i += 1;
        }
        html += "<blockquote>" + renderBlocks(quoted.join("\n")) + "</blockquote>";
        continue;
      }

      if (LIST_ITEM.test(line)) {
        var list = renderList(lines, i);
        html += list.html;
        i = list.next;
        continue;
      }

      // paragraph: gather until a blank line or the start of another block
      var para = [];
      while (i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !LIST_ITEM.test(lines[i]) &&
             !/^\s*>/.test(lines[i]) && !/^(#{1,6})\s+/.test(lines[i])) {
        para.push(lines[i]);
        i += 1;
      }
      if (para.length) {
        var inner = inline(para.join("\n")).replace(/\n/g, "<br>");
        // A figure is block content: inside <p> it is invalid, and the browser
        // un-nests it anyway, leaving a stray empty paragraph behind. Split the
        // paragraph around any figures and emit each piece at its own level.
        if (inner.indexOf('<figure class="gen-img"') !== -1) {
          html += splitFigures(inner);
        } else {
          html += "<p>" + inner + "</p>";
        }
      }
    }

    return html;
  }

  // "<p>text<br><figure…></figure><br>more</p>" -> paragraphs and bare figures.
  function splitFigures(inner) {
    var parts = inner.split(/(<figure class="gen-img"[\s\S]*?<\/figure>)/);
    var html = "";
    for (var i = 0; i < parts.length; i += 1) {
      var part = parts[i];
      if (!part) continue;
      if (i % 2 === 1) {
        html += part;
        continue;
      }
      var text = part.replace(/^(?:<br>)+/, "").replace(/(?:<br>)+$/, "");
      if (text) html += "<p>" + text + "</p>";
    }
    return html;
  }

  /* ------------------------------------------------------------ entry ---- */

  function render(source) {
    var text = String(source == null ? "" : source);
    // The image tool emits a bare content pointer before the real markdown
    // image; it renders as a dead link, so it is dropped here.
    text = text.replace(/^https?:\/\/googleusercontent\.com\/image_generation_content\/\S+\s*$/gm, "");
    return renderBlocks(text);
  }

  root.GWMarkdown = { render: render, inline: inline, escapeHtml: escapeHtml };
})(typeof window !== "undefined" ? window : this);
