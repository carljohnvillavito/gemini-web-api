/**
 * Thin public gateway in front of the python engine.
 *
 * Adds what the engine shouldn't own: API-key auth, per-IP rate limiting, CORS,
 * request size caps, and a health passthrough. Streams are piped, not buffered.
 *
 *   GEMINI_GATEWAY_KEY=secret node bin/gemini.js gateway --port 8788
 */

import { createServer } from 'node:http';
import { timingSafeEqual } from 'node:crypto';
import { Readable } from 'node:stream';

const PROXY_ROUTES = new Set([
  '/v1/chat',
  '/v1/ask',
  '/v1/chat/stream',
  '/v1/stream',
  '/v1/chat/completions',
  '/v1/raw',
]);

const OPEN_ROUTES = new Set(['/', '/health', '/v1/models', '/v1/config']);

const MAX_BODY = 1024 * 1024;

function json(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
    'access-control-allow-origin': '*',
  });
  res.end(body);
}

function safeEqual(a, b) {
  const left = Buffer.from(String(a));
  const right = Buffer.from(String(b));
  if (left.length !== right.length) return false;
  return timingSafeEqual(left, right);
}

/** Token bucket, 60 requests/min per IP, burst 30. */
class Limiter {
  constructor({ windowMs = 60_000, limit = 60, burst = 30 } = {}) {
    this.windowMs = windowMs;
    this.limit = limit;
    this.burst = burst;
    this.buckets = new Map();
  }

  allow(ip) {
    const now = Date.now();
    let bucket = this.buckets.get(ip);
    if (!bucket) {
      bucket = { tokens: this.burst, updated: now };
      this.buckets.set(ip, bucket);
    }
    const refill = ((now - bucket.updated) / this.windowMs) * this.limit;
    bucket.tokens = Math.min(this.burst, bucket.tokens + refill);
    bucket.updated = now;
    if (this.buckets.size > 10_000) this.buckets.clear();
    if (bucket.tokens < 1) return false;
    bucket.tokens -= 1;
    return true;
  }
}

async function readBody(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw new Error('request body too large');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

export function createGateway({
  upstream,
  key = '',
  limiter = new Limiter(),
  fetchImpl = fetch,
} = {}) {
  if (!upstream) throw new Error('createGateway requires upstream');

  return createServer(async (req, res) => {
    const url = new URL(req.url, 'http://gateway.local');
    const path = url.pathname;

    if (req.method === 'OPTIONS') {
      res.writeHead(204, {
        'access-control-allow-origin': '*',
        'access-control-allow-methods': 'GET,POST,OPTIONS',
        'access-control-allow-headers': 'authorization,content-type,x-api-key',
        'access-control-max-age': '86400',
      });
      return res.end();
    }

    const ip =
      req.headers['x-forwarded-for']?.toString().split(',')[0].trim() ||
      req.socket.remoteAddress ||
      'unknown';

    if (!limiter.allow(ip)) {
      return json(res, 429, { error: { type: 'RateLimited', message: 'too many requests' } });
    }

    if (key && !OPEN_ROUTES.has(path)) {
      const bearer = (req.headers.authorization || '').replace(/^Bearer\s+/i, '').trim();
      const supplied = req.headers['x-api-key'] || bearer;
      if (!supplied || !safeEqual(supplied, key)) {
        return json(res, 401, { error: { type: 'Unauthorized', message: 'missing or bad API key' } });
      }
    }

    if (!PROXY_ROUTES.has(path) && !OPEN_ROUTES.has(path)) {
      return json(res, 404, { error: { type: 'NotFound', message: `no route ${path}` } });
    }

    try {
      const init = { method: req.method, headers: {} };
      const accept = req.headers.accept;
      if (accept) init.headers.accept = accept;
      if (req.method === 'POST') {
        init.headers['content-type'] = 'application/json';
        init.body = await readBody(req);
        // Forward a client conversation header if present.
        const cid = req.headers['x-conversation-id'];
        if (cid) init.headers['x-conversation-id'] = cid.toString();
      }

      const upstreamRes = await fetchImpl(`${upstream}${path}${url.search}`, init);
      const headers = {
        'access-control-allow-origin': '*',
        'cache-control': upstreamRes.headers.get('cache-control') || 'no-cache, no-transform',
        'x-accel-buffering': 'no',
      };
      const type = upstreamRes.headers.get('content-type');
      if (type) headers['content-type'] = type;

      res.writeHead(upstreamRes.status, headers);
      if (!upstreamRes.body) return res.end();
      Readable.fromWeb(upstreamRes.body).on('error', () => res.destroy()).pipe(res);
    } catch (err) {
      if (!res.headersSent) {
        json(res, 502, { error: { type: 'GatewayError', message: String(err?.message || err) } });
      } else {
        res.destroy();
      }
    }
  });
}
