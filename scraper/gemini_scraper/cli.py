"""Python-side test harness. The node CLI is the user-facing one.

    python3 -m gemini_scraper.cli doctor          # every stage, with reasons
    python3 -m gemini_scraper.cli ask "hello"     # one shot
    python3 -m gemini_scraper.cli stream "hello"  # deltas
    python3 -m gemini_scraper.cli chat            # REPL
    python3 -m gemini_scraper.cli raw "hello"     # undecoded body
    python3 -m gemini_scraper.cli cookies         # parse check
    python3 -m gemini_scraper.cli login           # save cookies
    python3 -m gemini_scraper.cli serve           # run the API
    python3 -m gemini_scraper.cli payload "hi"    # print the request body
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from getpass import getpass

from . import __version__, envelope, modes, payloads
from .auth import CookieJar, parse_cookies, summary
from .config import COOKIE_FILE, load_cookies, save_cookies
from .constants import PAYLOAD_SHAPE
from .errors import AuthError, GeminiError
from .models import ChatRef
from .parser import ThinkingSplitter
from .session import GeminiWebClient

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"


def _ok(label: str, detail: str = "") -> None:
    print(f"  {GREEN}ok{RESET}   {label}{(' ' + DIM + detail + RESET) if detail else ''}")


def _bad(label: str, detail: str = "") -> None:
    print(f"  {RED}fail{RESET} {label}{(' ' + DIM + detail + RESET) if detail else ''}")


def _warn(label: str, detail: str = "") -> None:
    print(f"  {YELLOW}warn{RESET} {label}{(' ' + DIM + detail + RESET) if detail else ''}")


async def cmd_doctor(args) -> int:
    print(f"gemini-web-api {__version__}")
    print(f"\n{DIM}config{RESET}")
    print(f"  cookie file: {COOKIE_FILE} ({'present' if COOKIE_FILE.is_file() else 'missing'})")
    print(f"  payload shape: {PAYLOAD_SHAPE}")

    print(f"\n{DIM}cookies{RESET}")
    try:
        cookies = load_cookies()
    except GeminiError as exc:
        _bad("parse", str(exc))
        return 1
    if not cookies:
        _bad("no cookies configured", "run: gemini login")
        return 1
    try:
        jar = CookieJar(cookies)
    except AuthError as exc:
        _bad("validate", str(exc))
        return 1
    info = summary(jar)
    _ok("__Secure-1PSID present")
    if info["has_1psidts"]:
        _ok("__Secure-1PSIDTS present")
    else:
        _warn("__Secure-1PSIDTS missing", "will be requested on first call")
    if info["has_auth_cookie"]:
        _ok("SAPISID present", "request signing available")
    else:
        _bad("SAPISID missing", "generation requests are signed with SAPISIDHASH")
        return 1
    print(
        f"  {DIM}extra cookies: "
        f"{', '.join(k for k in info['cookies_present'] if k not in ('__Secure-1PSID', '__Secure-1PSIDTS')) or 'none'}"
        f"{RESET}"
    )

    print(f"\n{DIM}page tokens{RESET}")
    client = GeminiWebClient(jar.as_dict(), persist_cookies=False)
    try:
        tokens = await client.ensure_tokens()
        _ok("GET /app", "HTTP 200")
        _ok("SNlM0e token", tokens.at[:8] + "…")
        _ok("build label (cfb2h)", tokens.bl)
        if tokens.fsid:
            _ok("session id (f.sid)", tokens.fsid)
        _ok("api key (d2zJAe)", (tokens.api_key or "")[:10] + "…")
        _ok("generation host", tokens.host or "fallback")
    except GeminiError as exc:
        _bad("token scrape", str(exc))
        await client.close()
        return 1

    print(f"\n{DIM}generate probe{RESET}")
    try:
        reply = await client.generate(args.probe)
        _ok("conversations:streamGenerate", f"{len(reply.text)} chars, {reply.chunks} events")
        if reply.chat:
            _ok("conversation ref", f"{reply.chat.cid} / {reply.chat.rid}")
        if reply.title:
            _ok("title", reply.title)
        _ok("stream final", str(reply.is_final))
        print(f"\n{DIM}answer head{RESET}\n  " + reply.text[:160].replace("\n", "\n  "))
    except GeminiError as exc:
        _bad("conversations:streamGenerate", str(exc))
        body = client.last_body
        if body:
            print(f"  {DIM}body head:{RESET} {body[:400]}")
        print(f"  {DIM}hint: `raw` dumps the undecoded body; `inspect` re-checks the cookie state{RESET}")
        await client.close()
        return 1
    finally:
        await client.close()
    print(f"\n{GREEN}ready{RESET}")
    return 0


def _tool_list(args) -> list[str]:
    return modes.parse_tools(getattr(args, "tools", None))


def _chat_ref(value: str | None) -> ChatRef | None:
    """``--id c_abc`` or ``--id c_abc:r_def``.

    Continuation needs both ids; the server keys on the pair, so a bare ``c_``
    id only starts a fresh thread and is reported as such.
    """
    if not value:
        return None
    if ":" in value:
        cid, rid = value.split(":", 1)
        return ChatRef(cid=cid, rid=rid)
    return ChatRef(cid=value, rid="")


def _compose(ask: str, args) -> str:
    prompt, _ = modes.build_prompt(
        ask,
        system=getattr(args, "system", None),
        tools=_tool_list(args),
        think=bool(getattr(args, "think", False)),
    )
    return prompt


def _print_envelope(payload: dict, *, dim: str = DIM, reset: str = RESET) -> None:
    thoughts = (payload.get("thinking") or {}).get("data", {}).get("thought_process")
    if thoughts:
        print(f"{dim}thinking{RESET}")
        for line in thoughts.splitlines():
            print(f"{dim}  {line}{RESET}")
        print()
    print(payload.get("output") or "")
    bits = []
    if payload.get("conversationId"):
        bits.append(f"id {payload['conversationId']}")
    if payload.get("tokens"):
        bits.append(f"~{payload['tokens']} tok")
    if bits:
        print(f"{dim}{' · '.join(bits)}{RESET}")


async def cmd_ask(args) -> int:
    prompt = _compose(args.prompt, args)
    async with GeminiWebClient.from_config() as client:
        reply = await client.generate(prompt, _chat_ref(getattr(args, "id", None)))
        cid = reply.chat.cid if reply.chat else None
        payload = envelope.build(reply, args.prompt, cid)
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            _print_envelope(payload)
    return 0


async def cmd_stream(args) -> int:
    prompt = _compose(args.prompt, args)
    splitter = ThinkingSplitter()
    mode = None
    async with GeminiWebClient.from_config() as client:
        async for delta in client.astream(prompt, _chat_ref(getattr(args, "id", None))):
            for kind, text in splitter.feed(delta):
                if not text:
                    continue
                if kind == "thinking":
                    if mode != "thinking":
                        sys.stdout.write("\n" + DIM + "thinking: ")
                        mode = "thinking"
                    sys.stdout.write(text)
                else:
                    if mode != "output":
                        sys.stdout.write("\n\ngemini: ")
                        mode = "output"
                    sys.stdout.write(text)
                sys.stdout.flush()
        for kind, text in splitter.flush():
            if not text:
                continue
            if kind == "thinking":
                sys.stdout.write(text)
            else:
                if mode != "output":
                    sys.stdout.write("\n\ngemini: ")
                    mode = "output"
                sys.stdout.write(text)
        print()
        reply = client.last_reply
        cid = reply.chat.cid if reply.chat else None
        payload = envelope.build(reply, args.prompt, cid) if reply else None
        if payload:
            sys.stdout.write(f"{DIM}~{payload['tokens']} tok · id {cid or '-'}" + f"{RESET}\n")
    return 0


async def cmd_raw(args) -> int:
    async with GeminiWebClient.from_config() as client:
        body = await client.raw(args.prompt)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as handle:
                handle.write(body)
            print(f"wrote {len(body)} bytes to {args.out}")
        else:
            print(body)
    return 0


def cmd_cookies(_args) -> int:
    cookies = load_cookies()
    if not cookies:
        print("no cookies configured", file=sys.stderr)
        return 1
    jar = CookieJar(cookies)
    print(json.dumps(summary(jar), indent=2))
    return 0


async def cmd_inspect(args) -> int:
    """Classify any cookie blob: anonymous, expired, consent, blocked, usable."""
    from pathlib import Path

    from .inspect import inspect

    raw = args.cookie or ""
    if args.file:
        raw = Path(args.file).read_text(encoding="utf-8")
    cookies: dict[str, str] | None = None
    if raw:
        try:
            cookies = parse_cookies(raw)
        except AuthError as exc:
            print(f"{RED}{exc}{RESET}", file=sys.stderr)
            return 1
    else:
        cookies = load_cookies()

    report = await inspect(cookies)
    print(json.dumps(report, indent=2))
    result = report.get("result", {})
    state = str(result.get("state"))
    paint = GREEN if state == "usable" else (YELLOW if state == "anonymous" else RED)
    print(f"\n{paint}{state}{RESET} — {result.get('reason')}")
    if state == "usable":
        print(f"{DIM}verdict: proceed with `doctor` / `ask`{RESET}")
    elif state == "anonymous":
        print(f"{DIM}a logged-out jar only proves the failure path; generation needs __Secure-1PSID{RESET}")
    elif state == "signer-missing":
        print(f"{DIM}recopy the full google.com jar; SAPISID is what signs the request{RESET}")
    elif state == "expired":
        print(f"{DIM}recopy the Cookie header from a browser that is currently signed in{RESET}")
    return 0


def cmd_login(_args) -> int:
    print("Paste the Cookie: header from gemini.google.com (devtools -> Network -> any request).")
    print(f"{DIM}needs __Secure-1PSID and SAPISID; __Secure-1PSIDTS recommended{RESET}")
    raw = getpass("cookie: ")
    try:
        cookies = parse_cookies(raw)
        jar = CookieJar(cookies)
    except AuthError as exc:
        print(f"{RED}{exc}{RESET}", file=sys.stderr)
        return 1
    path = save_cookies(jar.as_dict())
    print(f"{GREEN}saved{RESET} {path} ({len(jar.as_dict())} cookies)")
    return 0


async def cmd_chat(args) -> int:
    chat: ChatRef | None = _chat_ref(getattr(args, "id", None))
    think = bool(getattr(args, "think", False))
    tools = getattr(args, "tools", None)
    print(f"{DIM}chat — /new resets, /think toggles reasoning, /tools search,image, /id, /exit{RESET}")
    async with GeminiWebClient.from_config() as client:
        while True:
            try:
                line = input("\nyou: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if not line:
                continue
            if line in ("/exit", "/quit"):
                return 0
            if line == "/new":
                chat = None
                print(f"{DIM}new conversation{RESET}")
                continue
            if line == "/think":
                think = not think
                print(f"{DIM}thinking {'on' if think else 'off'}{RESET}")
                continue
            if line.startswith("/tools"):
                tools = line[6:].strip() or None
                print(f"{DIM}tools {tools or 'cleared'}{RESET}")
                continue
            if line == "/id":
                print(f"{DIM}{(chat.cid + ':' + chat.rid) if chat else 'none yet'}{RESET}")
                continue

            prompt, _ = modes.build_prompt(
                line, system=getattr(args, "system", None), tools=modes.parse_tools(tools), think=think
            )
            splitter = ThinkingSplitter()
            mode = None
            try:
                async for delta in client.astream(prompt, chat):
                    for kind, text in splitter.feed(delta):
                        if not text:
                            continue
                        if kind == "thinking":
                            if mode != "thinking":
                                sys.stdout.write("\n" + DIM + "thinking: ")
                                mode = "thinking"
                            sys.stdout.write(text)
                        else:
                            if mode != "output":
                                sys.stdout.write("\n\ngemini: ")
                                mode = "output"
                            sys.stdout.write(text)
                        sys.stdout.flush()
                for kind, text in splitter.flush():
                    sys.stdout.write(text)
                print()
                if client.last_reply and client.last_reply.chat:
                    chat = client.last_reply.chat
                payload = envelope.build(client.last_reply, line, chat.cid if chat else None)
                sys.stdout.write(f"{DIM}~{payload['tokens']} tok · id {payload['conversationId'] or '-'}{RESET}\n")
            except GeminiError as exc:
                print(f"\n{RED}{type(exc).__name__}: {exc}{RESET}")


def cmd_payload(args) -> int:
    dump = payloads.debug_dump(args.prompt, None, args.shape)
    print(json.dumps(dump, indent=2))
    return 0


def cmd_serve(_args) -> int:
    from .server import main as serve_main

    serve_main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gemini_scraper", description="Gemini web chat scraper harness")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="test every stage and report where it breaks")
    doctor.add_argument("--probe", default="Reply with the single word: pong")
    doctor.set_defaults(func=cmd_doctor)

    ask = sub.add_parser("ask", help="one-shot prompt")
    ask.add_argument("prompt")
    ask.add_argument("--json", action="store_true", help="print the full envelope as JSON")
    ask.add_argument("--system", help="system instruction prepended to the prompt")
    ask.add_argument("--tools", help="comma-separated: search,image,canvas,deepsearch")
    ask.add_argument("--think", action="store_true", help="recover the reasoning trace")
    ask.add_argument("--id", help="conversation to continue: c_... or c_...:r_...")
    ask.set_defaults(func=cmd_ask)

    stream = sub.add_parser("stream", help="stream deltas to stdout")
    stream.add_argument("prompt")
    stream.add_argument("--system")
    stream.add_argument("--tools")
    stream.add_argument("--think", action="store_true")
    stream.add_argument("--id")
    stream.set_defaults(func=cmd_stream)

    raw = sub.add_parser("raw", help="dump the undecoded upstream body")
    raw.add_argument("prompt")
    raw.add_argument("--out", help="write body to a file")
    raw.set_defaults(func=cmd_raw)

    sub.add_parser("cookies", help="show parsed cookie summary").set_defaults(func=cmd_cookies)
    sub.add_parser("login", help="save cookies to the config file").set_defaults(func=cmd_login)

    inspect = sub.add_parser("inspect", help="classify any cookie blob (anonymous/expired/consent/usable)")
    inspect.add_argument("--cookie", help="raw cookie header, JSON, or Netscape dump")
    inspect.add_argument("--file", help="path to a cookie file")
    inspect.set_defaults(func=cmd_inspect)
    chat = sub.add_parser("chat", help="interactive REPL")
    chat.add_argument("--system")
    chat.add_argument("--tools")
    chat.add_argument("--think", action="store_true")
    chat.add_argument("--id")
    chat.set_defaults(func=cmd_chat)
    sub.add_parser("serve", help="run the HTTP API").set_defaults(func=cmd_serve)

    payload = sub.add_parser("payload", help="print the request body for a prompt")
    payload.add_argument("prompt")
    payload.add_argument("--shape", choices=["default", "minimal"])
    payload.set_defaults(func=cmd_payload)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = args.func(args)
    except GeminiError as exc:
        print(f"{RED}{type(exc).__name__}: {exc}{RESET}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if asyncio.iscoroutine(result):
        try:
            return asyncio.run(result)
        except GeminiError as exc:
            print(f"{RED}{type(exc).__name__}: {exc}{RESET}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
