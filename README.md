# gemini-web-api

Use the **Gemini web chat** (`https://gemini.google.com/app`) as an API — plain
HTTP, no official API key, no browser, no Selenium. Built for Termux: Python
does the scraping, Node does the CLI and the gateway.

```
prompt ──► python engine ──► geminiweb-pa.clients6.google.com (cookie + SAPISIDHASH)
                │
                ├─ SSE stream ──► playground / node CLI / gateway
                └─ JSON        ──► OpenAI-compatible /v1/chat/completions
```

The scraper reproduces what the browser does after you type a message:

1. `GET /app` with your cookies → scrape `SNlM0e`, `cfb2h` (build label),
   `FdrFJe`, the ESF API key (`d2zJAe`) and the generation host (`GK6dn`).
2. Sign the request: `Authorization: SAPISIDHASH <ts>_<sha1(ts + " " + SAPISID + " " + origin)>`.
3. `POST {host}/v1/conversations:streamGenerate?alt=sse` with a JSPB body:
   `[["prompt"],["en"],["c_…","r_…"]]` — element 3 only when continuing a thread.
4. Read the server-sent events. Each event carries a full text snapshot; the
   transport diffs them into deltas, and `identifiers` gives back the
   `conversationId` / `requestId` needed for the next turn.

The old `/_/BardChatUi/.../StreamGenerate` + `f.req` path is gone; this build
uses the ESF host the "boq" UI talks to.

## Layout

```
scraper/gemini_scraper/     python engine
  constants.py              endpoints, headers, timeouts, shape switch
  auth.py                   cookie parsing, page-config scrape, SAPISIDHASH, rotation
  payloads.py               JSPB body builders (the one part that drifts)
  parser.py                 SSE decoder, snapshot/delta logic, thinking split
  modes.py                  system/tools/think -> prompt composition
  envelope.py               the response contract (user/thinking/output/tokens/id)
  session.py                httpx client, retries, stream diffing
  config.py                 cookie sourcing (env / file), safe persistence
  security.py               bearer gate, CORS, rate limit, headers, body cap
  keys.py                   stateless device keys (signed, localStorage-held)
  usage.py                  per-key usage counters (process memory, bounded)
  server.py                 starlette API: JSON, SSE, OpenAI shim, pages
  cli.py                    python harness (doctor / ask / stream / raw / serve)
  web/index.html            documentation landing page
  web/play.html             streaming playground
  web/dashboard.html        device key + usage dashboard
  web/app.css app.js        landing page styles + behaviour
  web/play.css play.js      playground styles + behaviour
  web/markdown.js           markdown renderer (pure, node-tested)
  web/dashboard.css .js     dashboard styles + behaviour
src/                        node layer
  config.js                 shared paths, cookie file, engine URL
  client.js                 engine HTTP client + SSE parser
  render.js                 markdown -> ANSI
  gateway.js                API key, rate limiting, proxy, CORS
bin/gemini.js               CLI
api/index.py                Vercel ASGI entry point
vercel.json                 function config + rewrite to api/index
test/                       node tests + SSE fixture
scraper/tests/              python parser/contract/security tests
```

## Install

```bash
cd ~/gemini-web-api
pip3 install -r requirements.txt      # httpx, starlette, uvicorn
node -v                               # 18.17+ (no npm install needed)
```

## Cookies

Two cookies matter:

- `__Secure-1PSID` — gates the app shell and the page config.
- `SAPISID` (or `__Secure-3PAPISID`) — signs every generation request.
  Without it the endpoint answers `500 Internal error`, which looks like a
  schema bug and is not one.

`__Secure-1PSIDTS` is refreshed opportunistically and persisted back to the file.

1. Open `gemini.google.com` signed in.
2. DevTools → Network → any request → **Copy → Cookie header**.
3. Save it:

```bash
gemini login --cookie "__Secure-1PSID=g.a000...; SAPISID=...; __Secure-1PSIDTS=..."
# or interactive:
gemini login
# or without the CLI:
export GEMINI_COOKIES='__Secure-1PSID=...; SAPISID=...'
```

Browser-extension exports (`[{ "name": "...", "value": "..." }, ...]`) work too:
`gemini login --file ~/cookies.json`.

Cookies land in `~/.config/gemini-web-api/cookies.json` (mode 600). The Python
engine reads the same file, so `login` once and both halves are set.

### Anonymous / logged-out cookie jars

They cannot generate. Google hands a signed-out browser tracking cookies
(`NID`, `AEC`, `SOCS`) and no `__Secure-1PSID`. What such a jar *is* good for is
exercising the failure paths, so the scraper can name the exact wall instead of
a generic error:

```bash
gemini inspect --cookie "NID=...; SOCS=..."
# {"result": {"state": "anonymous", ...}}
# anonymous — __Secure-1PSID is missing. That cookie is the whole session

gemini inspect --cookie "__Secure-1PSID=stale"
# expired — 1PSID present but ignored; recopy from a signed-in browser

gemini inspect --file ~/cookies.json     # header, JSON map, or Netscape dump
```

States: `usable`, `signer-missing`, `anonymous`, `expired`, `consent`, `blocked`,
`shell-only`, `unreachable`. `inspect` never needs a working session, so any blob
can be checked before it is wired into the engine.

## CLI

```bash
gemini doctor                        # stage-by-stage probe: cookies → tokens → generate
gemini inspect --cookie "NID=..."    # classify any blob before trusting it
gemini ask "explain quicksort in one paragraph"
gemini ask --think "why is the sky blue"
gemini ask --tools search,deepsearch "what changed in python 3.15"
gemini ask --system "answer in one sentence" --json "hi"
gemini stream "write a haiku"        # raw deltas as they arrive
gemini chat                          # REPL: /think /tools /new /id /exit
gemini serve | gateway | raw | health | status | models
```

`ask`/`stream`/`chat` auto-start the engine. The reasoning trace is printed
dimmed above the answer; the footer carries the conversation id and the token
estimate. `--id c_...:r_...` continues a thread from outside the REPL, `--json`
prints the envelope verbatim.

## HTTP API

Engine on `127.0.0.1:8787` (change with `GEMINI_HOST` / `GEMINI_PORT`).
Generation is a REST GET — everything the call needs is in the query string:

```bash
curl -s -G localhost:8787/v1/chat \
  --data-urlencode 'ask=what changed in python 3.15?' \
  --data-urlencode 'think=true' \
  --data-urlencode 'tools=search'
```

| parameter | required | meaning |
|---|---|---|
| `ask` | yes | the message (`prompt` / `message` / `input` also accepted) |
| `system` | no | system instruction, prepended to the message |
| `id` | no | conversation to continue: `c_…`, or `c_…:r_…` with an explicit request id |
| `think` | no | `true` recovers the reasoning trace; default `false` |
| `tools` | no | comma-separated: `search, image, canvas, deepsearch` |

Every generation surface returns the same object:

```json
{
  "user": "Hi",
  "thinking": {"status": true, "data": {"thought_process": "..."}},
  "output": "Hi! how can i help you today?",
  "tokens": 42,
  "conversationId": "c_1a2b3c"
}
```

`thinking.status` reports whether reasoning text actually came back — not
whether it was requested. `data` is `{}` when it is `false`. `tokens` is an
estimate (characters ÷ 4): the stream carries no usage metadata, and calling an
estimate exact would be a lie.

Tools and thinking are prompt-level. The observed request has no per-tool enum —
`search`, `image`, `canvas` and deep research are all triggered by what the
prompt asks for — so each knob adds one labelled instruction line and the wire
call is unchanged. `search` grounds the answer in current results, `image`
generates one (URLs come back appended to `output` as markdown), `canvas` asks
for a self-contained document, `deepsearch` asks for a multi-source cited
report.

`music` was removed on 2026-11-26. Four live calls — with the mode, without it,
and asking outright for an mp3 link — returned text only: zero audio markers,
zero audio attachments, zero URLs, and the model stating it has no audio tool.
A parameter that cannot produce its artefact is not shipped; `tools=music` now
fails validation with `400 ToolError`.

Media coverage, measured against a live session:

| tool | what comes back |
|---|---|
| `image` | a real `https://lh3.googleusercontent.com/gg-dl/...` URL, appended to `output` as `![](url)` |
| `canvas` | document text, no attachment |
| `search` / `deepsearch` | cited text, `globalSources` in the raw event |

The image URL is the same signed link the web app renders. Fetching it from a
plain HTTP client ends at a CDN 403 on the `gg-dl` -> `usercontent` hop, with or
without the session cookies; it renders in a signed-in browser tab.

Routes:

| method | path | notes |
|---|---|---|
| GET | `/` | playground UI |
| GET | `/health` | liveness, cookie/build state — never 500s |
| GET | `/dashboard` | device key + live usage |
| GET | `/v1/models`, `/v1/config` | metadata |
| GET, POST | `/v1/chat`, `/v1/ask` | the envelope above (`?stream=1` returns SSE) |
| GET, POST | `/v1/chat/stream`, `/v1/stream` | SSE: `thinking_delta`, `delta`, `done` |
| GET | `/v1/usage` | one snapshot from the instance that answered |
| GET | `/v1/usage/stream` | SSE, a snapshot every 2s from one pinned instance |
| POST | `/v1/chat/completions` | OpenAI shim, `stream` and `tools[]` supported |
| GET, POST | `/v1/raw` | upstream body head + structural probe |

POST takes the same fields as a JSON body, so `{"ask":"hi","think":true}` and
`?ask=hi&think=true` are equivalent. Bad parameters (missing `ask`, unknown
tool, unreadable boolean) come back as `400` with the reason, never a 500 shell.

### Authentication

Every `/v1/*` route except `/v1/keys/claim` needs a key: the deployment's master
key, or a device key minted at `/dashboard`. Three places carry it, checked in
this order:

| where | example | applies to |
|---|---|---|
| `authorization` header | `authorization: Bearer gk1.…` | every route |
| `x-api-key` header | `x-api-key: gk1.…` | every route |
| `key` or `api_key` query parameter | `?key=gk1.…` | **GET and HEAD only** |

A header wins when both are present, so a stale `?key=` in a copied URL cannot
override a correct header.

**Putting the key in the URL** — the short path for a browser address bar, a
`curl` one-liner, an `<img>`/`<a>` URL, or `EventSource`, which cannot set
request headers at all:

```bash
# simplest possible call: everything in the URL
curl "localhost:8787/v1/chat?ask=hello&key=$KEY"

# streaming, key in the URL, no headers at all
curl -N "localhost:8787/v1/stream?ask=count+to+five&key=$KEY"

# usage, straight from the browser address bar
# http://localhost:8787/v1/usage?key=gk1.…
```

`api_key` is accepted as a synonym, for clients that spell it that way:

```bash
curl "localhost:8787/v1/chat?ask=hello&api_key=$KEY"
```

The same URL works in a browser:

```
https://bilyabits-gemini.vercel.app/v1/chat?ask=hello&key=gk1.…
```

and from `EventSource`, where the header form is impossible:

```js
const url = `/v1/stream?ask=${encodeURIComponent(prompt)}&key=${encodeURIComponent(key)}`;
const source = new EventSource(url);
source.onmessage = (event) => {
  if (event.data === "[DONE]") return source.close();
  const frame = JSON.parse(event.data);
  if (frame.delta) append(frame.delta);
};
```

Query credentials are **GET/HEAD only** — `POST` takes the key in a header, so
it never ends up in a path. The trade-off is real and worth stating once: a URL
lands in access logs, browser history, and `Referer` headers, so a key in a
query string is more exposed than the same key in a header. Use the header form
for anything long-lived or server-side; use `?key=` for a quick call from a
browser, a one-off `curl`, or a client that cannot send headers.

Streaming frames:

```
data: {"event": "start", "think": true, "tools": ["search"]}
data: {"thinking_delta": "the user wants ..."}
data: {"delta": "\n\n4"}
data: {"event": "done", "thinking": {...}, "output": "4", "tokens": 3, "conversationId": "c_..."}
data: [DONE]
```

Reasoning deltas never appear inside `delta`, so a stream consumer can render
the thinking pane and the answer pane independently.

### OpenAI-compatible

```bash
curl -s localhost:8787/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model":"gemini-web","messages":[{"role":"user","content":"hi"}],"stream":false}'
```

Point any OpenAI client at `http://127.0.0.1:8787/v1` with any dummy key.

#### Tool calling

The upstream is a web chat with no function-calling API, so `tools[]` is served
by a prompt-level bridge rather than a wire protocol:

1. Every schema is rendered into the prompt as `name`, `description` and a
   compact JSON Schema, followed by one instruction: reply with a single fenced
   ```json {"tool": "...", "arguments": {...}}``` block, or plain prose.
2. The reply is parsed. A fenced object, a bare object, an array of calls and
   stringified `arguments` all work; the tool name must exist in the request.
3. A match becomes a real OpenAI `tool_calls` array with
   `finish_reason: "tool_calls"` and `content: null`.
4. A reply that names an unknown tool gets exactly one repair round trip. Prose
   passes through untouched, so a client that never calls a tool sees no
   difference.
5. `role: "tool"` results and assistant `tool_calls` are labelled in the
   transcript (`Tool result (bash): ...`, `Assistant called: bash({...})`) so the
   model can tell them from user turns. `tool_choice: "none"` disables the
   bridge.

```bash
curl -s localhost:8787/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model":"gemini-web",
       "messages":[{"role":"user","content":"read a.py"}],
       "tools":[{"type":"function","function":{"name":"read_file",
         "description":"Read a file.",
         "parameters":{"type":"object","properties":{"path":{"type":"string"}},
                       "required":["path"]}}}]}'
# -> choices[0].finish_reason == "tool_calls"
#    choices[0].message.tool_calls[0].function ==
#      {"name":"read_file","arguments":"{\"path\": \"a.py\"}"}
```

Because the call is emulated, it is not free: the reply is buffered (a streamed
tool call cannot be un-streamed), fidelity is high but not 100%, and parallel
calls are best-effort. It is enough for opencode, Cline, Continue and Aider to
run a real tool loop.

### Gateway

```bash
GEMINI_GATEWAY_KEY=sekret gemini gateway --port 8788
curl -s -G localhost:8788/v1/chat -H 'x-api-key: sekret' \
  --data-urlencode 'ask=hi' --data-urlencode 'think=true'
```

Adds bearer/x-api-key auth (constant-time compare), 60 req/min per IP with a
burst of 30, 1 MB body cap, CORS preflight, and piped streaming. `/` and
`/health` stay open for probes.

## When Google changes the schema

Three knobs, all env vars on the engine — no code edits:

- `GEMINI_PAYLOAD_SHAPE=minimal` — drops the `interface_locale` element for
  accounts whose interface language is unset and rejects the Locale message.
  Symptom: `HTTP 400` mentioning `interface_locale`.
- `GEMINI_EXTRA_HEADERS='{"x-goog-ext-…":"…"}'` — paste any extra headers the
  browser sends on the `streamGenerate` request. They are build-bound; the
  scraper does not guess them.
- `GEMINI_LOCALE` — interface locale sent in the body (default `en`).

The API key and host are scraped from the page config, so a rotated key needs
no action. `gemini doctor` prints each stage and the first one that fails.
`gemini raw "hi"` returns the undecoded body plus a probe (`chunks`, candidate
ids, lengths, chat ids) so a parser fix is a five-minute job.

## Behaviour notes

- One upstream session per engine process. Calls are serialised — parallel
  `streamGenerate` requests against the same account interleave badly.
- Conversations live in engine memory, keyed by the `c_*` id Gemini returns.
  Restart the engine and old ids are dropped (the API treats an unknown id as a
  fresh thread).
- `__Secure-1PSIDTS` is rotated opportunistically via
  `accounts.google.com/RotateCookies` and written back to the cookie file. If
  rotation fails the existing value keeps working until Google expires it.
- 429 is surfaced as `RateLimited` with `Retry-After` respected up to
  `GEMINI_MAX_RETRIES`.
- No output is buffered in the gateway or the SSE path; `x-accel-buffering: no`
  is set so reverse proxies don't hold frames.
- `system` is not a separate request field on this transport: it is prepended as
  a labelled instruction block, which is deterministic and testable. Field 33
  (`system_query`) exists in the shape but its inner encoding is unverified.
- `tokens` is an estimate and always has been; the upstream response carries
  `usedTokenStreaming` (a boolean) and `sessionContinuationToken`, not counts.

## Security and hosting

`scraper/gemini_scraper/security.py` is the whole policy surface, and every
switch is an environment variable so the same image runs locally and hosted.

| variable | local default | hosted default | purpose |
|---|---|---|---|
| `GEMINI_COOKIES_B64` | — | required | base64 of the cookie JSON (array or map) |
| `GEMINI_API_KEY` | — | required | bearer secret on every `/v1` route |
| `GEMINI_REQUIRE_KEY` | on only if a key exists | on | force the gate either way |
| `GEMINI_ALLOWED_ORIGINS` | `*` | none | comma-separated CORS allowlist |
| `GEMINI_RATE_LIMIT` | `0` (off) | `30`/min | per-client sliding window |
| `GEMINI_MAX_BODY` | `1048576` | `1048576` | request body ceiling in bytes |
| `GEMINI_ENABLE_RAW` | on | off | expose `/v1/raw` |
| `GEMINI_COOKIE_PERSIST` | on | off | write a rotated jar back to disk |
| `GEMINI_CLAIM_CODE` | — | — | optional lock: set it and minting needs the code |
| `GEMINI_KEY_SECRET` | derived from `GEMINI_API_KEY` | same | HMAC secret for device keys |
| `GEMINI_REVOKED_KIDS` | — | — | comma-separated device-key ids to refuse |

"Hosted" means `VERCEL` or `AWS_LAMBDA_FUNCTION_NAME` is set, or
`GEMINI_HOSTED=1`. On a hosted run the gate defaults **on** and, with no key
configured, generation routes answer `503 NotConfigured` instead of becoming an
unauthenticated proxy to the account in the jar.

### Usage across instances

Counters live in process memory, and a serverless deploy runs many processes:
one warm instance knows about the requests it served, a cold start begins at
zero. `/v1/usage` therefore returns an `instance` id with every snapshot, and
the dashboard keeps the newest snapshot per instance id in `localStorage` and
adds them up. Totals only move forward, and an instance that dies before
answering a poll is simply never counted — the page says so rather than
pretending otherwise. While the dashboard is open it holds `/v1/usage/stream`
so numbers tick within two seconds of a request landing on that instance.

### Device keys — the dashboard flow

The master key never has to leave your hands. Users open `/dashboard`, press
**generate**, and the browser mints its own key — no code, no account, nothing
to know beforehand:

- the key is `gk1.<payload>.<hmac-sha256>`, payload binds a random device id;
- it lives only in that browser's `localStorage` — **there is no key database
  anywhere in this project**; the server re-verifies the signature per request
  and remembers nothing;
- minting is deterministic per device: the same browser always receives the
  same key, so re-generating cannot multiply keys;
- the dashboard prints the full key once at generation, then shows live usage
  (requests, tokens, latency, tools, recent calls) from the serving instance
  plus an all-time ledger the device keeps for itself;
- revoke by listing the key id in `GEMINI_REVOKED_KIDS`; rotate everything by
  rotating `GEMINI_KEY_SECRET`. Mint attempts are rate-limited to 6/min;
- set `GEMINI_CLAIM_CODE` if you ever want to lock minting to code holders —
  unset (the default) keeps it one-click.

What that buys, concretely:

- **No secret on disk.** `GEMINI_COOKIES_B64` is the only cookie source; the
  decoder accepts a browser-extension array or a name→value map. `save_cookies`
  is a no-op for env-sourced jars and swallows `OSError`, so a read-only
  filesystem cannot break a request mid-flight.
- **Constant-time comparison.** `hmac.compare_digest` on the supplied bearer
  token, read from `authorization: Bearer …` or `x-api-key`.
- **Bounded input.** Content-length is rejected above the ceiling before the
  handler runs, and the streamed body is counted as it arrives, so a chunked
  upload cannot slip past.
- **Hardened responses.** `nosniff`, `X-Frame-Options: DENY`, `no-referrer`, a
  restrictive `Permissions-Policy`, COOP/CORP, HSTS behind TLS, and on the HTML
  pages a CSP with `script-src 'self'` and no `unsafe-inline` — which is why the
  landing page and playground ship external CSS/JS and zero inline styles.
- **Quiet diagnostics.** `/health` returns booleans, a version, a build label
  and the conversation count. The cookie path, the jar and the upstream key
  never appear. On hosted runs the generation host is dropped too.
- **Aliases locked.** `/v1/raw` is `404` unless explicitly enabled.

Stateless continuation: a cold serverless instance has an empty conversation
map, so pass the pair — `id=c_…:r_…`. Every JSON reply also carries
`x-gemini-request-id: r_…`, and the streaming `done` frame carries the same
value as `requestId`, so a client can assemble the pair itself.

## Deploy (Vercel)

`api/index.py` puts `scraper/` on `sys.path` and re-exports the ASGI `app`;
`vercel.json` routes every path into that function and bundles the `web/`
directory.

```bash
export GEMINI_API_KEY="$(openssl rand -hex 32)"
export GEMINI_COOKIES_B64="$(base64 -w0 ~/.config/gemini-web-api/cookies.json)"

printf '%s' "$GEMINI_API_KEY"     | vercel env add GEMINI_API_KEY production
printf '%s' "$GEMINI_COOKIES_B64" | vercel env add GEMINI_COOKIES_B64 production

vercel --prod
```

Then the usual check — unauthenticated must fail, authenticated must answer:

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  'https://bilyabits-gemini.vercel.app/v1/chat?ask=ping'          # 401
curl -s -H "authorization: Bearer $GEMINI_API_KEY" \
  'https://bilyabits-gemini.vercel.app/v1/chat?ask=ping'          # 200
```

Notes that matter on a serverless host: rate-limit windows are per warm
instance, the page tokens are scraped on the first invocation of each instance,
and `tools=image` returns a CDN URL that still needs a signed-in browser to
render (see the media notes above).

## Tests

```bash
node --test test/engine.test.js         # client query builder + gateway auth/ratelimit/proxy
python3 scraper/tests/test_parser.py    # parser, cookies, tokens, payloads
python3 scraper/tests/test_contract.py  # tools/thinking/prompt composition/envelope
python3 scraper/tests/test_security.py  # env gates, CORS, limits, headers, cookie sourcing
python3 scraper/tests/test_keys.py      # device keys: mint/verify/tamper/claim/revoke/usage
```

The parser fixture (`test/fixtures/stream_sse.txt`) is a real-shape SSE stream
with synthetic ids: snapshots, title event, history and disconnect frames.

## Termux notes

- `uvicorn` here is the pure-Python build (no `uvloop`/`httptools`), which is
  what installs cleanly on Android.
- Keep the engine on `127.0.0.1` unless you actually want LAN access; cookies
  are full account access.
- `pkg install python nodejs` covers both runtimes; `pip3 install -r
  requirements.txt` is the only install step.
