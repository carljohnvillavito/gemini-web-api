/** HTTP client for the local engine. Node 18+ fetch, no dependencies. */

import { ENGINE_URL } from './config.js';

export class EngineError extends Error {
  constructor(message, status, body) {
    super(message);
    this.name = 'EngineError';
    this.status = status;
    this.body = body;
  }
}

const VALID_TOOLS = new Set(['search', 'image', 'canvas', 'deepsearch']);

/**
 * Normalise `--tools search,image` into `['search', 'image']`.
 * Throws before the request so a typo never reaches the engine as a no-op.
 */
export function normalizeTools(tools) {
  if (!tools) return [];
  const list = Array.isArray(tools) ? tools : String(tools).split(',');
  const out = [];
  for (const piece of list) {
    const name = String(piece).trim().toLowerCase();
    if (!name) continue;
    if (!VALID_TOOLS.has(name)) {
      throw new Error(`unknown tool: ${name} (valid: ${[...VALID_TOOLS].join(', ')})`);
    }
    if (!out.includes(name)) out.push(name);
  }
  return out;
}

/** Build the GET query for one generation call. */
export function buildQuery({ ask, system, conversationId, think, tools } = {}) {
  if (!ask || !String(ask).trim()) throw new Error('ask is required');
  const params = new URLSearchParams();
  params.set('ask', String(ask));
  if (system && String(system).trim()) params.set('system', String(system));
  if (conversationId) params.set('id', String(conversationId));
  if (think) params.set('think', 'true');
  const list = normalizeTools(tools);
  if (list.length) params.set('tools', list.join(','));
  return params;
}

async function readError(res) {
  const text = await res.text();
  let message = text.slice(0, 500);
  try {
    const parsed = JSON.parse(text);
    message = parsed?.error?.message || message;
  } catch {}
  return new EngineError(`engine HTTP ${res.status}: ${message}`, res.status, text);
}

export async function health({ timeoutMs = 1500 } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${ENGINE_URL}/health`, { signal: controller.signal });
    if (!res.ok) return { ok: false, reachable: true, status: res.status };
    return { ...(await res.json()), ok: true, reachable: true };
  } catch (err) {
    return { ok: false, reachable: false, error: String(err) };
  } finally {
    clearTimeout(timer);
  }
}

/**
 * One generation call.
 * Resolves with the engine contract:
 *   {user, thinking:{status,data:{thought_process}}, output, tokens, conversationId}
 */
export async function chat({ ask, system, conversationId, think = false, tools, signal } = {}) {
  const query = buildQuery({ ask, system, conversationId, think, tools });
  const res = await fetch(`${ENGINE_URL}/v1/chat?${query}`, { signal });
  if (!res.ok) throw await readError(res);
  return res.json();
}

/**
 * Consume the engine's SSE stream.
 * onEvent receives each decoded frame:
 *   {event:"start"}, {thinking_delta}, {delta}, {event:"done"}, {event:"error"}
 * Resolves with the same contract as chat(), plus `chunks`.
 */
export async function chatStream({
  ask,
  system,
  conversationId,
  think = false,
  tools,
  onEvent,
  signal,
} = {}) {
  const query = buildQuery({ ask, system, conversationId, think, tools });
  const res = await fetch(`${ENGINE_URL}/v1/stream?${query}`, {
    headers: { accept: 'text/event-stream' },
    signal,
  });
  if (!res.ok) throw await readError(res);
  if (!res.body) throw new EngineError('engine returned no stream body', res.status);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let text = '';
  let thinkingText = '';
  let cid = conversationId ?? null;
  let chunks = 0;
  let tokens = 0;
  let error = null;

  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let split;
    while ((split = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, split);
      buffer = buffer.slice(split + 2);
      const line = frame.split('\n').find((l) => l.startsWith('data: '));
      if (!line) continue;
      const payload = line.slice(6).trim();
      if (payload === '[DONE]') continue;

      let event;
      try {
        event = JSON.parse(payload);
      } catch {
        continue;
      }
      if (event.thinking_delta) {
        thinkingText += event.thinking_delta;
        onEvent?.({ thinking_delta: event.thinking_delta });
      }
      if (event.delta) {
        text += event.delta;
        onEvent?.({ delta: event.delta });
      }
      if (event.event === 'done') {
        cid = event.conversationId ?? event.conversation_id ?? cid;
        chunks = event.chunks ?? 0;
        tokens = event.tokens ?? 0;
        thinkingText = event.thinking?.data?.thought_process || thinkingText;
        onEvent?.({ event: 'done', conversationId: cid, chunks, tokens });
      }
      if (event.event === 'error' || event.error) {
        error = event.message || event.error?.message || 'upstream error';
        onEvent?.({ event: 'error', message: error });
      }
    }
  }

  if (error) throw new EngineError(error, 502);
  return {
    user: ask,
    thinking: {
      status: Boolean(thinkingText.trim()),
      data: thinkingText.trim() ? { thought_process: thinkingText.trim() } : {},
    },
    output: text.trim(),
    tokens,
    conversationId: cid,
    chunks,
  };
}

export async function raw(prompt) {
  const res = await fetch(`${ENGINE_URL}/v1/raw`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ prompt }),
  });
  if (!res.ok) throw await readError(res);
  return res.json();
}

export async function models() {
  const res = await fetch(`${ENGINE_URL}/v1/models`);
  if (!res.ok) throw await readError(res);
  return res.json();
}
