#!/usr/bin/env node
/**
 * gemini — CLI over the local scraping engine.
 *
 *   gemini login              save cookies (paste header, or --cookie "...")
 *   gemini doctor             stage-by-stage probe, prints exactly what broke
 *   gemini ask "prompt"       one shot; --system --think --tools --id --json
 *   gemini stream "prompt"    one shot, streamed deltas
 *   gemini chat               REPL, keeps the conversation
 *   gemini serve              run the engine in the foreground
 *   gemini gateway            public gateway with API key + rate limit
 *   gemini raw "prompt"       undecoded upstream body
 *   gemini models | health | status
 */

import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import process from 'node:process';

import {
  ENGINE_URL,
  GATEWAY_KEY,
  GATEWAY_PORT,
  PYTHON,
  SCRAPER_DIR,
  COOKIE_FILE,
  parseCookieInput,
  readCookies,
  writeCookies,
} from '../src/config.js';
import { EngineError, chat, chatStream, health, models, raw } from '../src/client.js';
import { renderFooter, renderMarkdown, renderThinking } from '../src/render.js';
import { createGateway } from '../src/gateway.js';

const C = {
  reset: '\x1b[0m',
  dim: '\x1b[2m',
  bold: '\x1b[1m',
  green: '\x1b[32m',
  red: '\x1b[31m',
  yellow: '\x1b[33m',
  cyan: '\x1b[36m',
};

const color = (seq, text) =>
  process.stdout.isTTY && !process.env.NO_COLOR ? `${seq}${text}${C.reset}` : text;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function spawnEngine(stdio = 'ignore') {
  return spawn(PYTHON, ['-m', 'gemini_scraper.server'], {
    cwd: SCRAPER_DIR,
    env: process.env,
    stdio,
    detached: stdio === 'ignore',
  });
}

async function ensureEngine({ quiet = false } = {}) {
  const current = await health();
  if (current.reachable) return current;

  if (!quiet) console.error(color(C.dim, 'engine not running — starting it'));
  const child = spawnEngine('ignore');
  child.unref?.();

  for (let attempt = 0; attempt < 60; attempt += 1) {
    await sleep(500);
    const probe = await health();
    if (probe.reachable) return probe;
  }
  throw new Error(
    `engine did not come up on ${ENGINE_URL}. Run \`gemini serve\` in another shell to see its log.`,
  );
}

function fail(message) {
  console.error(color(C.red, message));
  process.exitCode = 1;
}

function tips(err) {
  if (err instanceof EngineError) {
    if (err.status === 401) {
      console.error(color(C.yellow, 'cookies rejected — run `gemini login` again with a fresh header'));
    }
    if (err.status === 429) {
      console.error(color(C.yellow, 'rate limited by google — wait a minute or use another account'));
    }
    if (err.status === 400) {
      console.error(color(C.dim, 'bad parameter — check --tools (search,image,canvas,deepsearch) and --think'));
    }
    if (err.status === 502) {
      console.error(color(C.dim, 'upstream refused the payload — `gemini raw "hi"` shows the body;'));
      console.error(color(C.dim, 'try GEMINI_PAYLOAD_SHAPE=minimal in the engine environment'));
    }
  }
}

// ------------------------------------------------------------------- commands

async function cmdLogin(args) {
  let rawCookie = args.cookie || process.env.GEMINI_COOKIES || '';

  if (!rawCookie && args.file) {
    try {
      rawCookie = readFileSync(args.file, 'utf8');
    } catch (err) {
      return fail(`could not read ${args.file}: ${err.message}`);
    }
  }

  if (!rawCookie) {
    console.log('Open gemini.google.com in a browser you are signed in to.');
    console.log('DevTools -> Network -> any request -> Copy -> Cookie header.');
    console.log(color(C.dim, 'Needs __Secure-1PSID at minimum; __Secure-1PSIDTS is kept fresh automatically.'));
    const rl = createInterface({ input: process.stdin, output: process.stdout });
    rawCookie = await new Promise((resolve) => rl.question('\ncookie: ', (answer) => {
      rl.close();
      resolve(answer);
    }));
  }

  try {
    const cookies = parseCookieInput(rawCookie);
    if (!cookies['__Secure-1PSID']) throw new Error('__Secure-1PSID is missing from that input');
    const path = writeCookies(cookies);
    console.log(color(C.green, `saved ${Object.keys(cookies).length} cookies`), color(C.dim, path));
    console.log(color(C.dim, `wrote to ${path}`));
  } catch (err) {
    fail(`login failed: ${err.message}`);
  }
}

function cmdDoctor() {
  const child = spawn(PYTHON, ['-m', 'gemini_scraper.cli', 'doctor'], {
    cwd: SCRAPER_DIR,
    stdio: 'inherit',
  });
  child.on('exit', (code) => {
    process.exitCode = code ?? 1;
  });
}

/** Classify a cookie blob. Runs in python because the probe lives there. */
function cmdInspect(args) {
  const pass = ['-m', 'gemini_scraper.cli', 'inspect'];
  if (args.cookie) pass.push('--cookie', args.cookie);
  if (args.file) pass.push('--file', args.file);
  const child = spawn(PYTHON, pass, {
    cwd: SCRAPER_DIR,
    stdio: 'inherit',
    env: process.env,
  });
  child.on('exit', (code) => {
    process.exitCode = code ?? 1;
  });
}

async function cmdAsk(args) {
  const prompt = args._.join(' ').trim();
  if (!prompt) {
    return fail('usage: gemini ask [--system S] [--think] [--tools search,image] [--id CONV] "..."');
  }
  try {
    await ensureEngine();
    const reply = await chat({
      ask: prompt,
      system: args.system,
      conversationId: args.id ?? args.conversation,
      think: args.think,
      tools: args.tools,
    });
    if (args.json) {
      console.log(JSON.stringify(reply, null, 2));
      return;
    }
    if (reply.thinking?.status) {
      process.stdout.write(renderThinking(reply.thinking.data.thought_process));
      process.stdout.write('\n');
    }
    process.stdout.write(renderMarkdown(reply.output || ''));
    process.stdout.write(renderFooter(reply));
  } catch (err) {
    fail(`ask failed: ${err.message}`);
    tips(err);
  }
}

async function cmdStream(args) {
  const prompt = args._.join(' ').trim();
  if (!prompt) {
    return fail('usage: gemini stream [--system S] [--think] [--tools ...] [--id CONV] "..."');
  }
  let mode = null;
  try {
    await ensureEngine();
    const reply = await chatStream({
      ask: prompt,
      system: args.system,
      conversationId: args.id ?? args.conversation,
      think: args.think,
      tools: args.tools,
      onEvent: (event) => {
        if (event.thinking_delta) {
          if (mode !== 'thinking') {
            process.stdout.write(color(C.dim, mode === null ? 'thinking: ' : '\n\nthinking: '));
            mode = 'thinking';
          }
          process.stdout.write(color(C.dim, event.thinking_delta));
        }
        if (event.delta) {
          if (mode !== 'output') {
            process.stdout.write(mode === null ? 'gemini: ' : '\n\ngemini: ');
            mode = 'output';
          }
          process.stdout.write(event.delta);
        }
      },
    });
    process.stdout.write('\n');
    process.stdout.write(renderFooter(reply));
  } catch (err) {
    process.stdout.write('\n');
    fail(`stream failed: ${err.message}`);
    tips(err);
  }
}

async function cmdChat(args) {
  try {
    const state = await ensureEngine();
    if (!state.cookies_configured) {
      console.log(color(C.yellow, 'no cookies saved — run `gemini login` first'));
    }
  } catch (err) {
    return fail(err.message);
  }

  const rl = createInterface({ input: process.stdin, output: process.stdout, prompt: 'you: ' });
  let conversationId = args.id ?? args.conversation ?? null;
  let think = Boolean(args.think);
  let tools = args.tools || '';
  const system = args.system || '';

  const hint = [
    '/new resets the thread',
    '/think toggles reasoning',
    '/tools search,image,canvas,deepsearch sets modes',
    '/id shows the conversation',
    '/exit quits',
  ].join(' · ');
  // Piped stdin closes the interface while a turn is in flight; prompting a
  // closed readline throws, so every prompt goes through this guard.
  const nextPrompt = () => {
    if (!rl.closed) rl.prompt();
  };

  console.log(color(C.dim, `chat — ${hint}`));
  nextPrompt();

  for await (const line of rl) {
    const prompt = line.trim();
    if (!prompt) {
      nextPrompt();
      continue;
    }
    if (prompt === '/exit' || prompt === '/quit') break;
    if (prompt === '/new') {
      conversationId = null;
      console.log(color(C.dim, 'new thread'));
      nextPrompt();
      continue;
    }
    if (prompt === '/think') {
      think = !think;
      console.log(color(C.dim, `thinking ${think ? 'on' : 'off'}`));
      nextPrompt();
      continue;
    }
    if (prompt.startsWith('/tools')) {
      tools = prompt.slice(6).trim();
      console.log(color(C.dim, tools ? `tools ${tools}` : 'tools cleared'));
      nextPrompt();
      continue;
    }
    if (prompt === '/id') {
      console.log(color(C.dim, conversationId || 'none yet'));
      nextPrompt();
      continue;
    }

    let mode = null;
    try {
      const reply = await chatStream({
        ask: prompt,
        system,
        conversationId,
        think,
        tools,
        onEvent: (event) => {
          if (event.thinking_delta) {
            if (mode !== 'thinking') {
              process.stdout.write(color(C.dim, mode === null ? '\nthinking: ' : '\n\nthinking: '));
              mode = 'thinking';
            }
            process.stdout.write(color(C.dim, event.thinking_delta));
          }
          if (event.delta) {
            if (mode !== 'output') {
              process.stdout.write(mode === null ? '\ngemini: ' : '\n\ngemini: ');
              mode = 'output';
            }
            process.stdout.write(event.delta);
          }
        },
      });
      conversationId = reply.conversationId ?? conversationId;
      process.stdout.write('\n');
      process.stdout.write(renderFooter(reply));
    } catch (err) {
      process.stdout.write('\n');
      console.log(color(C.red, `error: ${err.message}`));
      tips(err);
    }
    nextPrompt();
  }
  rl.close();
}

function cmdServe() {
  console.log(color(C.dim, `engine -> ${ENGINE_URL}  (ctrl-c to stop)`));
  const child = spawn(PYTHON, ['-m', 'gemini_scraper.server'], {
    cwd: SCRAPER_DIR,
    stdio: 'inherit',
    env: process.env,
  });
  const stop = () => child.kill('SIGINT');
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);
  child.on('exit', (code) => {
    process.exitCode = code ?? 0;
  });
}

async function cmdGateway(args) {
  const port = Number(args.port || GATEWAY_PORT);
  if (!GATEWAY_KEY) {
    console.log(color(C.yellow, 'GEMINI_GATEWAY_KEY is unset — the gateway will accept anonymous calls'));
  }
  try {
    await ensureEngine({ quiet: true });
  } catch (err) {
    return fail(err.message);
  }
  const server = createGateway({ upstream: ENGINE_URL, key: GATEWAY_KEY });
  server.listen(port, args.host || '127.0.0.1', () => {
    console.log(color(C.green, `gateway listening on http://${args.host || '127.0.0.1'}:${port}`));
    console.log(color(C.dim, `upstream ${ENGINE_URL} · auth ${GATEWAY_KEY ? 'on' : 'off'}`));
    console.log(color(C.dim, 'POST /v1/chat/completions is OpenAI-compatible'));
  });
  server.on('error', (err) => fail(`gateway error: ${err.message}`));
}

async function cmdRaw(args) {
  const prompt = args._.join(' ').trim();
  if (!prompt) return fail('usage: gemini raw "your prompt"');
  try {
    await ensureEngine();
    const data = await raw(prompt);
    console.log(JSON.stringify(data.probe, null, 2));
    console.log(color(C.dim, `\n--- body head (${data.bytes} bytes) ---`));
    console.log(data.body_head);
  } catch (err) {
    fail(`raw failed: ${err.message}`);
    tips(err);
  }
}

async function cmdModels() {
  try {
    await ensureEngine({ quiet: true });
    const list = await models();
    for (const model of list.data || []) console.log(`${model.id}\t${model.owned_by}`);
  } catch (err) {
    fail(`models failed: ${err.message}`);
  }
}

async function cmdHealth() {
  const status = await health();
  if (!status.reachable) {
    console.log(color(C.red, `engine unreachable at ${ENGINE_URL}`));
    console.log(color(C.dim, 'start it with `gemini serve` or `npm run serve`'));
    return;
  }
  const ready = status.cookies_configured;
  console.log(`${color(ready ? C.green : C.yellow, ready ? 'cookies ok' : 'no cookies')}  ${color(C.dim, ENGINE_URL)}`);
  for (const [key, value] of Object.entries(status)) {
    if (key === 'ok' || key === 'reachable') continue;
    console.log(`  ${color(C.dim, key.padEnd(20))} ${Array.isArray(value) ? value.join(', ') : value}`);
  }
}

async function cmdStatus() {
  const cookies = readCookies();
  console.log(`cookie file   ${COOKIE_FILE}`);
  console.log(`cookies saved ${cookies ? Object.keys(cookies).length : 0}`);
  const status = await health();
  console.log(`engine        ${status.reachable ? 'up' : 'down'} (${ENGINE_URL})`);
  if (status.reachable) {
    console.log(`build label   ${status.build_label || '-'}`);
    console.log(`host          ${status.generation_host || '-'}`);
    console.log(`api key       ${status.api_key_loaded ? 'loaded' : '-'}`);
    console.log(`shape         ${status.payload_shape}`);
  }
}

function usage() {
  console.log(`gemini ${process.env.npm_package_version || '1.0.0'} — scrape the gemini web app

  gemini login [--cookie "..."]   save cookies from a signed-in browser
  gemini inspect [--cookie|--file] classify a cookie blob before trusting it
  gemini doctor                   probe cookies, page tokens, generate
  gemini ask "..."                one shot; --system --think --tools --id --json
  gemini stream "..."             one shot, streamed; same flags
  gemini chat                     interactive thread (/think /tools /new /id)
  gemini serve                    run the engine (foreground)
  gemini gateway [--port 8788]    public gateway, key + rate limit
  gemini raw "..."                dump the upstream body
  gemini models | health | status

  tools: search,image,canvas,deepsearch (comma separated)

env: GEMINI_PORT=8787 GEMINI_GATEWAY_KEY=... GEMINI_PAYLOAD_SHAPE=minimal`);
}

function parseArgs(argv) {
  const out = { _: [], flags: new Set() };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--cookie') out.cookie = argv[(i += 1)];
    else if (arg === '--file') out.file = argv[(i += 1)];
    else if (arg === '--conversation') out.conversation = argv[(i += 1)];
    else if (arg === '--id') out.id = argv[(i += 1)];
    else if (arg === '--system') out.system = argv[(i += 1)];
    else if (arg === '--tools' || arg === '--tool') out.tools = argv[(i += 1)];
    else if (arg === '--think') out.think = true;
    else if (arg === '--no-think') out.think = false;
    else if (arg === '--json') out.json = true;
    else if (arg === '--port') out.port = argv[(i += 1)];
    else if (arg === '--host') out.host = argv[(i += 1)];
    else if (arg === '--verbose' || arg === '-v') out.verbose = true;
    else if (arg.startsWith('--')) out.flags.add(arg);
    else out._.push(arg);
  }
  return out;
}

const commands = {
  login: cmdLogin,
  doctor: cmdDoctor,
  inspect: cmdInspect,
  ask: cmdAsk,
  stream: cmdStream,
  chat: cmdChat,
  serve: cmdServe,
  gateway: cmdGateway,
  raw: cmdRaw,
  models: cmdModels,
  health: cmdHealth,
  status: cmdStatus,
};

async function main() {
  const [command, ...rest] = process.argv.slice(2);
  if (!command || command === 'help' || command === '--help' || command === '-h') {
    usage();
    return;
  }
  const handler = commands[command];
  if (!handler) {
    fail(`unknown command: ${command}`);
    usage();
    return;
  }
  const args = parseArgs(rest);
  await handler(args);
}

main().catch((err) => {
  fail(err?.stack || String(err));
  process.exitCode = 1;
});
