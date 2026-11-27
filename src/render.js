/** Minimal markdown -> ANSI for terminal output. No deps, no wrapping. */

const C = {
  reset: '\x1b[0m',
  bold: '\x1b[1m',
  dim: '\x1b[2m',
  italic: '\x1b[3m',
  underline: '\x1b[4m',
  code: '\x1b[38;5;252m\x1b[48;5;236m',
  head: '\x1b[1m\x1b[38;5;111m',
  accent: '\x1b[38;5;141m',
};

const useColor = process.stdout.isTTY && !process.env.NO_COLOR;

function paint(seq, text) {
  return useColor ? `${seq}${text}${C.reset}` : text;
}

function inline(text) {
  let out = text;
  out = out.replace(/`([^`]+)`/g, (_, code) => paint(C.code, ` ${code} `));
  out = out.replace(/\*\*([^*]+)\*\*/g, (_, b) => paint(C.bold, b));
  out = out.replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, (_, i) => paint(C.italic, i));
  out = out.replace(/\[([^\]]+)\]\((https?:[^)]+)\)/g, (_, label, url) => `${label} ${paint(C.dim, url)}`);
  return out;
}

export function renderMarkdown(src) {
  const fenceSplit = String(src).split(/```/);
  const out = [];

  fenceSplit.forEach((block, index) => {
    if (index % 2 === 1) {
      const newline = block.indexOf('\n');
      const lang = newline === -1 ? '' : block.slice(0, newline).trim();
      const body = (newline === -1 ? '' : block.slice(newline + 1)).replace(/\n$/, '');
      if (lang) out.push(paint(C.dim, `  ${lang}`));
      out.push(
        body
          .split('\n')
          .map((line) => paint(C.code, `  ${line}  `))
          .join('\n'),
      );
      return;
    }

    for (const chunk of block.split(/\n{2,}/)) {
      const text = chunk.trim();
      if (!text) continue;

      if (/^#{1,6}\s/.test(text) && text.split('\n').length === 1) {
        out.push(paint(C.head, text.replace(/^#+\s*/, '')));
        continue;
      }

      if (text.split('\n').every((line) => /^\s*[-*]\s+/.test(line) || !line.trim())) {
        out.push(
          text
            .split('\n')
            .filter((line) => line.trim())
            .map((line) => '  • ' + inline(line.replace(/^\s*[-*]\s+/, '')))
            .join('\n'),
        );
        continue;
      }

      if (text.split('\n').every((line) => /^\s*\d+[.)]\s+/.test(line) || !line.trim())) {
        out.push(
          text
            .split('\n')
            .filter((line) => line.trim())
            .map((line) => '  ' + inline(line.trim()))
            .join('\n'),
        );
        continue;
      }

      out.push(inline(text));
    }
  });

  return out.join('\n\n') + '\n';
}

/**
 * Render a recovered reasoning trace: dim, italic, quoted gutter, so it reads
 * as a side channel and never as part of the answer.
 */
export function renderThinking(src, { width = 0 } = {}) {
  const body = String(src || '').trim();
  if (!body) return '';
  const lines = body.split('\n').map((line) => {
    const text = width > 0 && line.length > width ? `${line.slice(0, width - 1)}…` : line;
    return paint(C.dim, `  ${C.italic}${text}`);
  });
  return [paint(C.dim, '  thinking'), ...lines].join('\n') + '\n';
}

/** One-line footer: conversation id and estimated completion tokens. */
export function renderFooter({ conversationId, tokens, chunks } = {}) {
  const bits = [];
  if (conversationId) bits.push(`id ${conversationId}`);
  if (typeof tokens === 'number' && tokens > 0) bits.push(`~${tokens} tok`);
  if (chunks) bits.push(`${chunks} chunks`);
  if (!bits.length) return '';
  return paint(C.dim, bits.join(' · ')) + '\n';
}
