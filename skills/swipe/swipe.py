#!/usr/bin/env python3
"""Swipe decision decks: serve a card page, collect the answers, hand them back.

  swipe.py validate DECK.json                         -> errors fail; thin details only warn
  swipe.py start DECK.json [--open] [--ttl SECONDS]   -> JSON: session, url, inline_html, height
  swipe.py wait SESSION [--timeout SECONDS]           -> prints the result; exit 3 if none yet
  swipe.py stop SESSION

Python 3 standard library only. The server binds 127.0.0.1 and exits once a result arrives.
"""
import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("SWIPE_HOME", Path.home() / ".cache" / "swipe-skill"))
FRAME_HEIGHT = 640
CARD_KEYS = {"id", "question", "context", "details", "tradeoffs", "yes", "no", "recommend", "why", "ifYes", "ifNo"}
THIN_DETAILS = 200  # characters; shorter details draw a (non-fatal) warning

STANDALONE_CSS = """
:root{--background:#f6f5f2;--foreground:#1c1b19;--card:#fff;--card-foreground:#1c1b19;--muted:#eceae5;
--muted-foreground:#6b6862;--border:#dedbd4;--ring:#8a867e;--primary:#1c1b19;--primary-foreground:#fff;
--secondary:#eceae5;--secondary-foreground:#1c1b19;--success:#1f9d57;--destructive:#d64545;--info:#2f6fde;
--warning:#c98a00;--code-background:#f0eee9;--radius:10px;
--font-sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;--font-mono:ui-monospace,SFMono-Regular,Menlo,monospace}
@media (prefers-color-scheme:dark){:root{--background:#151514;--foreground:#ecebe8;--card:#1f1f1d;
--card-foreground:#ecebe8;--muted:#2a2a27;--muted-foreground:#a09d96;--border:#34332f;--ring:#77746d;
--primary:#ecebe8;--primary-foreground:#151514;--secondary:#2a2a27;--secondary-foreground:#ecebe8;
--success:#3ecf7c;--destructive:#f0666a;--info:#6ba1ff;--warning:#e6b03c;--code-background:#262624}}
html{background:var(--background)}body{margin:0;padding:24px 16px}
"""


def fail(msg):
    print(f"swipe: {msg}", file=sys.stderr)
    sys.exit(1)


def validate(deck):
    """Return (errors, stats) for a deck dict. stats["warnings"] lists non-fatal issues."""
    errors, seen = [], set()
    stats = {"cards": 0, "depth": 0, "warnings": []}
    if not isinstance(deck, dict):
        return ["deck must be a JSON object"], stats
    if not isinstance(deck.get("title"), str) or not deck["title"].strip():
        errors.append("deck.title: required string")
    if not isinstance(deck.get("cards"), list) or not deck["cards"]:
        errors.append("deck.cards: required non-empty list")
        return errors, stats

    def walk(cards, where, depth):
        stats["depth"] = max(stats["depth"], depth)
        for i, card in enumerate(cards):
            at = f"{where}[{i}]"
            if not isinstance(card, dict):
                errors.append(f"{at}: must be an object")
                continue
            stats["cards"] += 1
            cid = card.get("id")
            if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", cid):
                errors.append(f"{at}.id: required, letters/digits/._- only")
            elif cid in seen:
                errors.append(f"{at}.id: duplicate '{cid}'")
            else:
                seen.add(cid)
                at = f"{where}[{cid}]"
            if not isinstance(card.get("question"), str) or not card["question"].strip():
                errors.append(f"{at}.question: required string")
            for key in card.keys() - CARD_KEYS:
                errors.append(f"{at}.{key}: unknown key (allowed: {', '.join(sorted(CARD_KEYS))})")
            for key in ("context", "details", "yes", "no", "why"):
                if key in card and not isinstance(card[key], str):
                    errors.append(f"{at}.{key}: must be a string")
            tradeoffs = card.get("tradeoffs")
            if tradeoffs is not None:
                if not isinstance(tradeoffs, dict) or not tradeoffs or tradeoffs.keys() - {"yes", "no"}:
                    errors.append(f"{at}.tradeoffs: must be an object with 'yes' and/or 'no' lists")
                else:
                    for side, items in tradeoffs.items():
                        if not isinstance(items, list) or not items or not all(
                                isinstance(t, str) and t.strip() for t in items):
                            errors.append(f"{at}.tradeoffs.{side}: must be a non-empty list of strings")
            details = card.get("details")
            if not isinstance(details, str) or not details.strip():
                stats["warnings"].append(f"{at}: no details; the pull-down sheet will be empty")
            elif len(details.strip()) < THIN_DETAILS:
                stats["warnings"].append(
                    f"{at}: details are short ({len(details.strip())} chars); "
                    "cover what each answer does, trade-offs and evidence")
            if card.get("recommend") not in (None, "yes", "no"):
                errors.append(f"{at}.recommend: must be 'yes' or 'no'")
            for key in ("ifYes", "ifNo"):
                if key in card:
                    if not isinstance(card[key], list):
                        errors.append(f"{at}.{key}: must be a list of cards")
                    else:
                        walk(card[key], f"{at}.{key}", depth + 1)

    walk(deck["cards"], "cards", 1)
    return errors, stats


def load_deck(path):
    try:
        text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        deck = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot read deck: {exc}")
    errors, stats = validate(deck)
    if errors:
        fail("invalid deck:\n  " + "\n  ".join(errors))
    for warning in stats["warnings"]:
        print(f"swipe: warning: {warning}", file=sys.stderr)
    return deck, stats


def build_html(deck, endpoint, standalone):
    html = (HERE / "card.html").read_text(encoding="utf-8")
    deck_json = json.dumps(deck, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("/*__STANDALONE_CSS__*/", STANDALONE_CSS if standalone else "")
    html = html.replace('"__ENDPOINT__"', json.dumps(endpoint))
    return html.replace("__DECK_JSON__", deck_json)


def write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def session_dir(arg):
    path = Path(arg)
    if not path.is_dir():
        path = HOME / arg
    if not (path / "deck.json").is_file():
        fail(f"no such session: {arg}")
    return path


# ---------------------------------------------------------------- server

def serve(sdir, ttl):
    deck = json.loads((sdir / "deck.json").read_text(encoding="utf-8"))
    token = (sdir / "token").read_text().strip()
    base = f"/s/{token}"
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

        def reply(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "content-type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def route(self):
            path = self.path.split("?", 1)[0].rstrip("/")
            return path[len(base):] if path.startswith(base) else None

        def do_OPTIONS(self):
            self.reply(204, b"")

        def do_GET(self):
            route = self.route()
            if route == "":
                origin = f"http://{self.headers.get('Host')}"
                self.reply(200, build_html(deck, origin + base, True), "text/html")
            elif route == "/state":
                state = {"history": [], "done": (sdir / "result.json").exists(),
                         "discarded": (sdir / "discarded").exists()}
                progress = sdir / "progress.json"
                if progress.exists():
                    state["history"] = json.loads(progress.read_text(encoding="utf-8")).get("history", [])
                self.reply(200, json.dumps(state))
            else:
                self.reply(404, '{"error":"not found"}')

        def do_POST(self):
            route = self.route()
            if route == "/discard":
                if not (sdir / "result.json").exists():
                    write_atomic(sdir / "discarded", time.strftime("%H:%M:%S"))
                self.reply(200, '{"ok":true}')
                return
            if route not in ("/progress", "/result"):
                self.reply(404, '{"error":"not found"}')
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                assert isinstance(payload.get("result"), dict)
            except Exception:
                self.reply(400, '{"error":"bad payload"}')
                return
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            write_atomic(sdir / "progress.json", text)
            if route == "/result":
                write_atomic(sdir / "result.json", text)
                done.set()
            self.reply(200, '{"ok":true}')

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    write_atomic(sdir / "port", str(httpd.server_address[1]))
    (sdir / "pid").write_text(str(os.getpid()))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    end, grace = time.time() + ttl, 1.5
    while not done.is_set() and time.time() < end:
        if (sdir / "discarded").exists():
            grace = 6  # stay up so open pages poll /state and show "discarded"
            break
        done.wait(0.5)
    time.sleep(grace)  # let the page's last response flush
    httpd.shutdown()


# ---------------------------------------------------------------- commands

def cmd_validate(args):
    _, stats = load_deck(args.deck)
    warned = len(stats["warnings"])
    print(f"ok: {stats['cards']} cards, max depth {stats['depth']}" + (f", {warned} warning(s)" if warned else ""))


def cmd_start(args):
    deck, stats = load_deck(args.deck)
    slug = re.sub(r"[^a-z0-9]+", "-", deck["title"].lower()).strip("-")[:32] or "deck"
    sdir = HOME / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}"
    sdir.mkdir(parents=True)
    write_atomic(sdir / "deck.json", json.dumps(deck, ensure_ascii=False, indent=2))
    (sdir / "token").write_text(secrets.token_urlsafe(16))
    with open(sdir / "server.log", "w") as log:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_serve", str(sdir), "--ttl", str(args.ttl)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )
    deadline = time.time() + 8
    while not (sdir / "port").exists():
        if time.time() > deadline:
            fail(f"server did not start; see {sdir / 'server.log'}")
        time.sleep(0.05)
    port = (sdir / "port").read_text().strip()
    endpoint = f"http://127.0.0.1:{port}/s/{(sdir / 'token').read_text().strip()}"
    write_atomic(sdir / "inline.html", build_html(deck, endpoint, False))
    if args.open:
        webbrowser.open(endpoint)
    print(json.dumps({
        "session": str(sdir),
        "url": endpoint,
        "inline_html": str(sdir / "inline.html"),
        "height": FRAME_HEIGHT,
        "cards": stats["cards"],
        "wait": f"python3 {Path(__file__).resolve()} wait {sdir}",
    }, indent=2))


def session_status(sdir):
    if (sdir / "result.json").exists():
        return "answered"
    if (sdir / "discarded").exists():
        return "discarded"
    return "open"


def cmd_wait(args):
    sdir = session_dir(args.session)
    deadline = time.time() + args.timeout
    result = sdir / "result.json"
    while session_status(sdir) == "open" and time.time() < deadline:
        time.sleep(0.4)
    if session_status(sdir) == "discarded":
        print("Deck was DISCARDED: no answers were given. Do not act on it.")
        sys.exit(4)
    if result.exists():
        payload = json.loads(result.read_text(encoding="utf-8"))
        print(payload["result"]["summary"])
        print(f"\nFull result: {result}")
        return
    progress = sdir / "progress.json"
    if progress.exists():
        payload = json.loads(progress.read_text(encoding="utf-8"))
        print("No final answer yet. Progress so far (not sent):")
        print(payload["result"]["summary"])
    else:
        print("No answer yet; the deck has not been touched.")
    port, token = (sdir / "port").read_text().strip(), (sdir / "token").read_text().strip()
    print(f"\nStill open at http://127.0.0.1:{port}/s/{token} : run wait again to keep listening.")
    sys.exit(3)


def cmd_discard(args):
    """Reject a deck: mark it discarded (unless already answered) and shut its server down."""
    sdir = session_dir(args.session)
    status = session_status(sdir)
    if status == "answered":
        print("answered (nothing to discard; answers kept)")
    else:
        write_atomic(sdir / "discarded", time.strftime("%H:%M:%S"))
        print("discarded")  # the server sees the marker and exits after a short grace period


def cmd_status(args):
    sdir = session_dir(args.session)
    print(session_status(sdir))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("validate"); p.add_argument("deck"); p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("start"); p.add_argument("deck"); p.add_argument("--open", action="store_true")
    p.add_argument("--ttl", type=int, default=4 * 3600); p.set_defaults(fn=cmd_start)
    p = sub.add_parser("wait"); p.add_argument("session"); p.add_argument("--timeout", type=int, default=1500)
    p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("discard", aliases=["stop"]); p.add_argument("session"); p.set_defaults(fn=cmd_discard)
    p = sub.add_parser("status"); p.add_argument("session"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("_serve"); p.add_argument("session"); p.add_argument("--ttl", type=int, default=4 * 3600)
    p.set_defaults(fn=lambda a: serve(Path(a.session), a.ttl))
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
