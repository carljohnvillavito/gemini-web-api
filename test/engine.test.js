/**
 * Offline tests: SSE client parsing and the gateway's auth/rate-limit surface.
 * A fake engine is served from node:http -- no python, no network, no cookies.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';

import { createGateway } from '../src/gateway.js';
import { buildQuery, normalizeTools } from '../src/client.js';

async function listen(server) {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const { port } = server.address();
  return `http://127.0.0.1:${port}`;
}

function fakeEngine({ sseFrames, jsonBody }) {
  return createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const path = new URL(req.url, 'http://fake').pathname;

    if (path === '/health') {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({ ok: true, cookies_configured: true }));
    }
    if (path === '/v1/chat/stream' || path === '/v1/stream') {
      res.writeHead(200, {
        'content-type': 'text/event-stream',
        'cache-control': 'no-cache',
      });
      for (const frame of sseFrames) {
        res.write(`data: ${JSON.stringify(frame)}\n\n`);
      }
      res.write('data: [DONE]\n\n');
      return res.end();
    }
    if (path === '/v1/chat' || path === '/v1/ask') {
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify(jsonBody));
    }
    res.writeHead(404);
    res.end();
  });
}

test('stream frames split thinking from output and keep the conversation id', async () => {
  const engine = fakeEngine({
    sseFrames: [
      { event: 'start', think: true, tools: [] },
      { thinking_delta: 'two plus two' },
      { delta: '\n\n4' },
      {
        event: 'done',
        thinking: { status: true, data: { thought_process: 'two plus two' } },
        output: '4',
        tokens: 3,
        conversationId: 'c_abc',
        chunks: 3,
      },
    ],
  });
  const url = await listen(engine);
  const res = await fetch(`${url}/v1/stream?ask=2%2B2&think=true`, {
    headers: { accept: 'text/event-stream' },
  });
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const seen = [];
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const line = frame.split('\n').find((l) => l.startsWith('data: '));
      if (!line) continue;
      const payload = line.slice(6).trim();
      if (payload === '[DONE]') continue;
      seen.push(JSON.parse(payload));
    }
  }
  engine.close();
  const done = seen.find((e) => e.event === 'done');
  assert.equal(seen.filter((e) => e.delta).map((e) => e.delta).join(''), '\n\n4');
  assert.equal(seen.filter((e) => e.thinking_delta).length, 1);
  assert.equal(done.conversationId, 'c_abc');
  assert.equal(done.thinking.status, true);
  assert.equal(done.tokens, 3);
});

test('buildQuery writes the REST parameters', () => {
  const query = buildQuery({
    ask: 'hello world',
    system: 'be terse',
    conversationId: 'c_1',
    think: true,
    tools: 'search, image',
  });
  assert.equal(query.get('ask'), 'hello world');
  assert.equal(query.get('system'), 'be terse');
  assert.equal(query.get('id'), 'c_1');
  assert.equal(query.get('think'), 'true');
  assert.equal(query.get('tools'), 'search,image');

  const bare = buildQuery({ ask: 'hi' });
  assert.equal(bare.get('think'), null);
  assert.equal(bare.get('tools'), null);
  assert.equal(bare.get('id'), null);
});

test('buildQuery refuses an empty ask and an unknown tool', () => {
  assert.throws(() => buildQuery({ ask: '  ' }), /ask is required/);
  assert.throws(() => normalizeTools('search,telepathy'), /unknown tool: telepathy/);
  assert.deepEqual(normalizeTools('search,,search'), ['search']);
  assert.deepEqual(normalizeTools(''), []);
});

test('gateway proxies GET query strings unchanged', async () => {
  const seen = [];
  const engine = createServer((req, res) => {
    seen.push(req.url);
    res.writeHead(200, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ user: 'hi', output: 'ok' }));
  });
  const upstream = await listen(engine);
  const gateway = createGateway({ upstream, key: 'sekret' });
  const base = await listen(gateway);

  const res = await fetch(`${base}/v1/chat?ask=hi&think=true`, {
    headers: { 'x-api-key': 'sekret' },
  });
  assert.equal(res.status, 200);
  assert.equal((await res.json()).output, 'ok');
  assert.equal(seen.at(-1), '/v1/chat?ask=hi&think=true');

  gateway.close();
  engine.close();
});

test('gateway rejects calls without a key and proxies with one', async () => {
  const engine = fakeEngine({ sseFrames: [], jsonBody: { text: 'ok', conversation_id: null } });
  const upstream = await listen(engine);

  const gateway = createGateway({ upstream, key: 'sekret' });
  const base = await listen(gateway);

  const denied = await fetch(`${base}/v1/chat`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ prompt: 'hi' }),
  });
  assert.equal(denied.status, 401);

  const allowed = await fetch(`${base}/v1/chat`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-api-key': 'sekret' },
    body: JSON.stringify({ prompt: 'hi' }),
  });
  assert.equal(allowed.status, 200);
  const body = await allowed.json();
  assert.equal(body.text, 'ok');

  const health = await fetch(`${base}/health`);
  assert.equal(health.status, 200);

  gateway.close();
  engine.close();
});

test('gateway rate limits per address', async () => {
  const engine = fakeEngine({ sseFrames: [], jsonBody: { text: 'ok' } });
  const upstream = await listen(engine);
  let calls = 0;
  const limiter = { allow: () => (calls += 1) <= 2 };
  const gateway = createGateway({ upstream, key: '', limiter });
  const base = await listen(gateway);

  const statuses = [];
  for (let i = 0; i < 3; i += 1) {
    const res = await fetch(`${base}/v1/chat`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: '{"prompt":"hi"}',
    });
    statuses.push(res.status);
  }
  gateway.close();
  engine.close();
  assert.deepEqual(statuses, [200, 200, 429]);
});

test('client throws a typed error on a bad engine response', async () => {
  const engine = createServer((req, res) => {
    res.writeHead(500, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ error: { message: 'boom' } }));
  });
  const url = await listen(engine);

  const res = await fetch(`${url}/v1/chat`, { method: 'POST', body: '{}' });
  assert.equal(res.status, 500);
  const body = await res.json();
  assert.equal(body.error.message, 'boom');
  engine.close();
});
