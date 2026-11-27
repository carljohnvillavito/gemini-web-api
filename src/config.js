/**
 * Paths and env for the node half. Mirrors scraper/gemini_scraper/config.py so
 * both sides read the same cookie file.
 */

import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const PORT = process.env.GEMINI_PORT || '8787';

export const ENGINE_URL = (
  process.env.GEMINI_API_URL || `http://127.0.0.1:${PORT}`
).replace(/\/+$/, '');

export const CONFIG_DIR =
  process.env.GEMINI_CONFIG_DIR ||
  join(process.env.XDG_CONFIG_HOME || join(homedir(), '.config'), 'gemini-web-api');

export const COOKIE_FILE = join(CONFIG_DIR, 'cookies.json');

export const SRC_ROOT = new URL('..', import.meta.url).pathname;
export const SCRAPER_DIR = join(SRC_ROOT, 'scraper');
export const PYTHON = process.env.GEMINI_PYTHON || 'python3';

export const GATEWAY_PORT = Number(process.env.GEMINI_GATEWAY_PORT || 8788);
export const GATEWAY_KEY = process.env.GEMINI_GATEWAY_KEY || process.env.GEMINI_API_KEY || '';

export function readCookies() {
  try {
    const parsed = JSON.parse(readFileSync(COOKIE_FILE, 'utf8'));
    if (parsed && typeof parsed === 'object' && Object.keys(parsed).length > 0) return parsed;
    return null;
  } catch {
    return null;
  }
}

export function writeCookies(cookies) {
  mkdirSync(CONFIG_DIR, { recursive: true, mode: 0o700 });
  writeFileSync(COOKIE_FILE, JSON.stringify(cookies, null, 2) + '\n', { mode: 0o600 });
  return COOKIE_FILE;
}

/** Accept a Cookie header, a JSON map, or a Netscape cookies.txt dump. */
export function parseCookieInput(raw) {
  const text = String(raw || '').trim();
  if (!text) throw new Error('empty cookie input');

  if (text.startsWith('{') || text.startsWith('[')) {
    const data = JSON.parse(text);
    if (Array.isArray(data)) {
      const jar = {};
      for (const entry of data) {
        if (entry && typeof entry === 'object' && entry.name && entry.value != null) {
          jar[String(entry.name)] = String(entry.value);
        }
      }
      if (!Object.keys(jar).length) throw new Error('cookie JSON array contained no name/value pairs');
      return jar;
    }
    const jar = {};
    for (const [key, value] of Object.entries(data)) {
      if (value != null) jar[key] = String(value);
    }
    if (!Object.keys(jar).length) throw new Error('cookie JSON contained no pairs');
    return jar;
  }

  const lines = text.split(/\r?\n/);
  if (lines.some((line) => line.split('\t').length >= 7)) {
    const jar = {};
    for (const line of lines) {
      if (!line.trim() || line.startsWith('#')) continue;
      const parts = line.split('\t');
      if (parts.length >= 7) jar[parts[5].trim()] = parts[6].trim();
    }
    if (Object.keys(jar).length) return jar;
  }

  let header = text;
  if (/^cookie:/i.test(header)) header = header.replace(/^cookie:\s*/i, '');
  const jar = {};
  for (const chunk of header.split(';')) {
    const piece = chunk.trim();
    if (!piece.includes('=')) continue;
    const idx = piece.indexOf('=');
    jar[piece.slice(0, idx).trim()] = piece.slice(idx + 1).trim();
  }
  if (!Object.keys(jar).length) throw new Error('could not parse cookies');
  return jar;
}
