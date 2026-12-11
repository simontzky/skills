#!/usr/bin/env python3
"""Swipe decision decks: serve a card page, collect the answers, hand them back.

  swipe.py validate DECK.json                         -> errors fail; thin details only warn
  swipe.py start DECK.json [--open] [--ttl SECONDS]   -> JSON: session, url, inline_html, height
  swipe.py wait SESSION [--timeout SECONDS]           -> prints the result; exit 3 if none yet
  swipe.py status SESSION                             -> open | answered | discarded | expired
  swipe.py discard SESSION                            -> reject the deck (alias: stop)
  swipe.py doctor                                     -> hub, reachability and Tailscale report
  swipe.py expose [--https PORT]                      -> publish the hub on this tailnet over HTTPS

Python 3 standard library only; runs on macOS, Linux and Windows. One shared hub process
serves every deck on 127.0.0.1:<SWIPE_PORT, default 7391>, each under its own secret token.
Phones and other machines reach it through `tailscale serve` (HTTPS, tailnet only) or through
SWIPE_PUBLIC_URL; the page tries that address first and falls back to 127.0.0.1.
"""
import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
IS_WINDOWS = os.name == "nt"


def default_home():
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "swipe-skill"


HOME = Path(os.environ.get("SWIPE_HOME") or default_home())
PORT = int(os.environ.get("SWIPE_PORT") or 7391)
HUB_IDLE = 10 * 60  # seconds the hub stays up with no open deck
FRAME_HEIGHT = 640
CARD_KEYS = {"id", "question", "context", "details", "tradeoffs", "yes", "no", "recommend", "why",
             "images", "ifYes", "ifNo"}
THIN_DETAILS = 200  # characters; shorter details draw a (non-fatal) warning
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif"}
EMBED_MAX = 256 * 1024        # images up to this size are embedded in the page as data URIs
EMBED_TOTAL = 3 * 1024 * 1024  # ...until the page carries this much; the rest are served by the hub
IMAGE_MAX = 25 * 1024 * 1024
MD_IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*([^)\s]+)\s*\)")
TOKEN_ROUTE = re.compile(r"/s/([A-Za-z0-9_-]{8,})(/[^?#]*)?$")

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


def fail(msg, code=1):
    print(f"swipe: {msg}", file=sys.stderr)
    sys.exit(code)


def py_cmd():
    """How to re-run this script from a shell on this OS."""
    parts = [sys.executable, str(Path(__file__).resolve())]
    return subprocess.list2cmdline(parts) if IS_WINDOWS else " ".join(shlex.quote(p) for p in parts)


# ---------------------------------------------------------------- deck

def is_remote_src(src):
    return bool(re.match(r"(?i)^(https?:|data:image/)", src))


def card_image_srcs(card):
    """Every image source a card names: its `images` list and Markdown images in context/details."""
    srcs = []
    for img in card.get("images") or []:
        src = img if isinstance(img, str) else img.get("src") if isinstance(img, dict) else None
        if isinstance(src, str):
            srcs.append(src)
    for key in ("context", "details"):
        if isinstance(card.get(key), str):
            srcs.extend(m.group(2) for m in MD_IMAGE.finditer(card[key]))
    return srcs


def resolve_local(src, base_dir):
    path = Path(os.path.expanduser(src[7:] if src.startswith("file://") else src))
    return path if path.is_absolute() else (base_dir / path)


def validate(deck, base_dir=None):
    """Return (errors, stats) for a deck dict. stats["warnings"] lists non-fatal issues."""
    errors, seen = [], set()
    stats = {"cards": 0, "depth": 0, "images": 0, "warnings": []}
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
            images = card.get("images")
            if images is not None:
                if not isinstance(images, list) or not images:
                    errors.append(f"{at}.images: must be a non-empty list")
                else:
                    for j, img in enumerate(images):
                        ok = isinstance(img, str) and img.strip() or (
                            isinstance(img, dict) and isinstance(img.get("src"), str) and img["src"].strip()
                            and not img.keys() - {"src", "alt"}
                            and isinstance(img.get("alt", ""), str))
                        if not ok:
                            errors.append(f"{at}.images[{j}]: a path/URL string or {{\"src\", \"alt\"}}")
            for src in card_image_srcs(card):
                stats["images"] += 1
                if is_remote_src(src):
                    continue
                if base_dir is None:
                    continue
                path = resolve_local(src, base_dir)
                if not path.is_file():
                    errors.append(f"{at}: image not found: {src}")
                elif path.suffix.lower() not in IMAGE_EXT:
                    errors.append(f"{at}: not an image type ({', '.join(sorted(IMAGE_EXT))}): {src}")
                elif path.stat().st_size > IMAGE_MAX:
                    errors.append(f"{at}: image over {IMAGE_MAX // 2**20} MB: {src}")
                elif path.stat().st_size > 4 * 2**20:
                    stats["warnings"].append(f"{at}: large image ({path.stat().st_size // 2**20} MB), "
                                             f"slow on a phone: {src}")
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
    base_dir = Path.cwd() if path == "-" else Path(path).resolve().parent
    errors, stats = validate(deck, base_dir)
    if errors:
        fail("invalid deck:\n  " + "\n  ".join(errors))
    for warning in stats["warnings"]:
        print(f"swipe: warning: {warning}", file=sys.stderr)
    return deck, stats, base_dir


def bundle_images(deck, base_dir, sdir):
    """Rewrite local image paths: small ones become data URIs, the rest are copied to the
    session and referenced as `swipe-img:<n>`, which the page loads from the hub."""
    budget = [EMBED_TOTAL]
    done = {}

    def convert(src):
        if is_remote_src(src):
            return src
        path = resolve_local(src, base_dir).resolve()
        if path in done:
            return done[path]
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() == ".svg":
            ctype = "image/svg+xml"
        if size <= EMBED_MAX and size <= budget[0]:
            budget[0] -= size
            out = f"data:{ctype};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        else:
            (sdir / "img").mkdir(exist_ok=True)
            n = len(list((sdir / "img").iterdir()))
            shutil.copyfile(path, sdir / "img" / f"{n}{path.suffix.lower()}")
            out = f"swipe-img:{n}"
        done[path] = out
        return out

    def walk(cards):
        for card in cards or []:
            if card.get("images"):
                card["images"] = [{"src": convert(i), "alt": ""} if isinstance(i, str)
                                  else {"src": convert(i["src"]), "alt": i.get("alt", "")}
                                  for i in card["images"]]
            for key in ("context", "details"):
                if isinstance(card.get(key), str):
                    card[key] = MD_IMAGE.sub(lambda m: f"![{m.group(1)}]({convert(m.group(2))})", card[key])
            walk(card.get("ifYes"))
            walk(card.get("ifNo"))

    walk(deck["cards"])
    return deck


def build_html(deck, endpoints, standalone):
    html = (HERE / "card.html").read_text(encoding="utf-8")
    deck_json = json.dumps(deck, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("/*__STANDALONE_CSS__*/", STANDALONE_CSS if standalone else "")
    html = html.replace('"__ENDPOINTS__"', json.dumps(endpoints).replace("</", "<\\/"))
    return html.replace("__DECK_JSON__", deck_json)


def write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(20):  # Windows refuses to replace a file another process has open
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def session_dir(arg):
    path = Path(arg)
    if not path.is_dir():
        path = HOME / arg
    if not (path / "deck.json").is_file():
        fail(f"no such session: {arg}")
    return path


def session_status(sdir):
    if (sdir / "result.json").exists():
        return "answered"
    if (sdir / "discarded").exists():
        return "discarded"
    meta = read_json(sdir / "session.json", {})
    if meta.get("expires") and time.time() > meta["expires"]:
        return "expired"
    return "open"


# ---------------------------------------------------------------- reachability

def tailscale_bin():
    found = shutil.which("tailscale")
    if found:
        return found
    candidates = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale"]
    if IS_WINDOWS:
        candidates.append(str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"))
    return next((c for c in candidates if Path(c).is_file()), None)


def tailscale(*args, timeout=4):
    exe = tailscale_bin()
    if not exe:
        return None
    try:
        out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return out if out.returncode == 0 else None


def tailscale_serve_url():
    """The https://host[:port][/mount] that `tailscale serve` proxies to this hub, if any."""
    out = tailscale("serve", "status", "--json")
    if not out:
        return None
    try:
        status = json.loads(out.stdout or "{}")
    except ValueError:
        return None
    for hostport, web in (status.get("Web") or {}).items():
        for mount, handler in (web.get("Handlers") or {}).items():
            proxy = (handler or {}).get("Proxy") or ""
            m = re.match(r"^(?:https?://)?(127\.0\.0\.1|localhost|\[::1\])?:?(\d+)/?$", proxy)
            if m and int(m.group(2)) == PORT:
                host = hostport[:-4] if hostport.endswith(":443") else hostport
                return f"https://{host}{mount.rstrip('/')}"
    return None


def public_base():
    env = os.environ.get("SWIPE_PUBLIC_URL", "").strip().rstrip("/")
    if env:
        return env, "SWIPE_PUBLIC_URL"
    url = tailscale_serve_url()
    return (url, "tailscale serve") if url else (None, None)


# ---------------------------------------------------------------- delivery to the agent thread

def t3_target(mode):
    """(thread_id, cli) when answers can be pushed into the calling T3 thread, else (None, None)."""
    if mode == "wait":
        return None, None
    thread = os.environ.get("T3CODE_THREAD_ID", "").strip()
    cli = os.environ.get("T3CODE_CLI_PATH", "").strip() or shutil.which("t3")
    ok = bool(re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", thread)) and bool(cli) and Path(cli).is_file()
    if mode == "thread" and not ok:
        fail("--deliver thread needs T3CODE_THREAD_ID and the t3 CLI (run inside a T3 Code thread)")
    return (thread, cli) if ok else (None, None)


DELIVER_LOCK = threading.Lock()


def deliver(sdir, kind, summary=""):
    with DELIVER_LOCK:  # a retried POST must not wake the agent twice
        return _deliver(sdir, kind, summary)


def _deliver(sdir, kind, summary):
    """Send the answers (or the discard) into the agent's thread as its next message.
    Returns True when delivered, False when it failed, None when this deck has no thread.
    Idempotent: a deck is delivered at most once."""
    meta = read_json(sdir / "session.json", {})
    thread, cli = meta.get("thread_id"), meta.get("t3_cli")
    if not thread or not cli:
        return None
    marker = sdir / "delivered"
    if marker.exists():
        return True
    title = (read_json(sdir / "deck.json", {}) or {}).get("title", "")
    if kind == "result":
        message = (f"[swipe] Answers from the deck \"{title}\", sent by the user from the deck:\n\n{summary}\n\n"
                   f"Full result: {sdir / 'result.json'}\nSession: {sdir}")
    else:
        message = (f"[swipe] The user DISCARDED the deck \"{title}\" without answering. "
                   f"Do not act on it.\nSession: {sdir}")
    env = dict(os.environ)
    if meta.get("t3_home"):
        env["T3CODE_HOME"] = meta["t3_home"]
    try:
        out = subprocess.run([cli, "thread", "send", thread, "-"], input=message, text=True,
                             capture_output=True, timeout=30, env=env)
        ok = out.returncode == 0
        err = (out.stderr or out.stdout).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        ok, err = False, str(exc)
    if ok:
        write_atomic(marker, time.strftime("%H:%M:%S"))
    else:
        write_atomic(sdir / "delivery-error.txt", err[-2000:] or "unknown error")
    sys.stderr.write(f"{time.strftime('%H:%M:%S')} deliver {kind} -> thread {thread}: {'ok' if ok else err[-300:]}\n")
    return ok


# ---------------------------------------------------------------- hub (server)

def hub_version():
    digest = hashlib.sha1()
    for name in ("swipe.py", "card.html"):
        digest.update((HERE / name).read_bytes())
    return digest.hexdigest()[:12]


def hub_health(timeout=1.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if data.get("swipe") else {"foreign": True}
    except urllib.error.HTTPError:
        return {"foreign": True}
    except (OSError, ValueError):
        return None


def spawn_detached(args, log_path):
    kwargs = {"stdin": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000008  # DETACHED_PROCESS
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    with open(log_path, "a", encoding="utf-8") as log:
        subprocess.Popen(args, stdout=log, stderr=log, **kwargs)


def stop_pid(pid):
    try:
        os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
    except (OSError, ValueError):
        pass


def ensure_hub():
    """Make sure a hub running this version of the code listens on PORT."""
    HOME.mkdir(parents=True, exist_ok=True)
    version = hub_version()
    health = hub_health()
    if health and health.get("foreign"):
        fail(f"port {PORT} is taken by something else; set SWIPE_PORT to a free port")
    if health and health.get("version") == version:
        return
    if health:  # an older hub: replace it so the page and the server match
        try:
            stop_pid(int((HOME / "hub.pid").read_text().strip()))
        except (OSError, ValueError):
            fail(f"an outdated swipe hub holds port {PORT} and its pid is unknown; stop it and retry")
        for _ in range(40):
            if not hub_health(0.3):
                break
            time.sleep(0.1)
    spawn_detached([sys.executable, str(Path(__file__).resolve()), "_hub"], HOME / "hub.log")
    deadline = time.time() + 8
    while time.time() < deadline:
        health = hub_health(0.5)
        if health and health.get("version") == version:
            return
        time.sleep(0.1)
    fail(f"swipe hub did not start on port {PORT}; see {HOME / 'hub.log'}")


def run_hub():
    version = hub_version()
    tokens = {}
    lock = threading.Lock()
    last_open = [time.time()]

    def lookup(token):
        with lock:
            sdir = tokens.get(token)
            if sdir and sdir.is_dir():
                return sdir
            tokens.clear()
            for meta_path in HOME.glob("*/session.json"):
                meta = read_json(meta_path, {})
                if meta.get("token"):
                    tokens[meta["token"]] = meta_path.parent
            return tokens.get(token)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

        def reply(self, code, body, ctype="application/json", charset=True):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if charset else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "content-type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def target(self):
            path = self.path.split("?", 1)[0].rstrip("/")
            m = TOKEN_ROUTE.search(path)
            if not m:
                return None, path
            return lookup(m.group(1)), (m.group(2) or "")

        def do_OPTIONS(self):
            self.reply(204, b"")

        def do_GET(self):
            sdir, route = self.target()
            if sdir is None:
                if route.endswith("/health"):
                    self.reply(200, json.dumps({"swipe": True, "version": version}))
                else:
                    self.reply(404, '{"error":"not found"}')
                return
            if route == "":
                deck = read_json(sdir / "deck.json")
                self.reply(200, build_html(deck, [""], True), "text/html")
            elif route == "/state":
                status = session_status(sdir)
                progress = read_json(sdir / "progress.json", {})
                self.reply(200, json.dumps({"history": progress.get("history", []),
                                            "done": status == "answered",
                                            "discarded": status in ("discarded", "expired"),
                                            "status": status}))
            elif re.fullmatch(r"/img/\d+", route):
                n = route.rsplit("/", 1)[1]
                files = [p for p in (sdir / "img").glob(f"{n}.*") if p.suffix in IMAGE_EXT]
                if not files:
                    self.reply(404, '{"error":"not found"}')
                    return
                ctype = "image/svg+xml" if files[0].suffix == ".svg" else (
                    mimetypes.guess_type(files[0].name)[0] or "application/octet-stream")
                self.reply(200, files[0].read_bytes(), ctype, charset=False)
            else:
                self.reply(404, '{"error":"not found"}')

        do_HEAD = do_GET

        def do_POST(self):
            sdir, route = self.target()
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
            except (ValueError, OSError):
                self.reply(400, '{"error":"bad request"}')
                return
            if sdir is None:
                self.reply(404, '{"error":"not found"}')
                return
            status = session_status(sdir)
            if route == "/discard":
                if status != "answered":
                    write_atomic(sdir / "discarded", time.strftime("%H:%M:%S"))
                    if status == "open":
                        deliver(sdir, "discard")
                self.reply(200, '{"ok":true}')
                return
            if route not in ("/progress", "/result"):
                self.reply(404, '{"error":"not found"}')
                return
            if status not in ("open", "answered"):
                self.reply(410, json.dumps({"error": status}))
                return
            try:
                payload = json.loads(raw.decode("utf-8"))
                assert isinstance(payload.get("result"), dict)
            except Exception:
                self.reply(400, '{"error":"bad payload"}')
                return
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            write_atomic(sdir / "progress.json", text)
            delivered = None
            if route == "/result":
                write_atomic(sdir / "result.json", text)
                delivered = deliver(sdir, "result", str(payload["result"].get("summary", "")))
            self.reply(200, json.dumps({"ok": True, "delivered": delivered}))

    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        fail(f"cannot bind 127.0.0.1:{PORT}: {exc}")
    httpd.daemon_threads = True
    write_atomic(HOME / "hub.pid", str(os.getpid()))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    sys.stderr.write(f"{time.strftime('%H:%M:%S')} swipe hub {version} on 127.0.0.1:{PORT}\n")
    try:
        while True:
            time.sleep(15)
            if any(session_status(p.parent) == "open" for p in HOME.glob("*/session.json")):
                last_open[0] = time.time()
            elif time.time() - last_open[0] > HUB_IDLE:
                break
    except KeyboardInterrupt:
        pass
    httpd.shutdown()
    try:
        if (HOME / "hub.pid").read_text().strip() == str(os.getpid()):
            (HOME / "hub.pid").unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- commands

def cmd_validate(args):
    _, stats, _ = load_deck(args.deck)
    warned = len(stats["warnings"])
    print(f"ok: {stats['cards']} cards, max depth {stats['depth']}"
          + (f", {stats['images']} image(s)" if stats["images"] else "")
          + (f", {warned} warning(s)" if warned else ""))


def cmd_start(args):
    deck, stats, base_dir = load_deck(args.deck)
    ensure_hub()
    slug = re.sub(r"[^a-z0-9]+", "-", deck["title"].lower()).strip("-")[:32] or "deck"
    sdir = HOME / f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}-{secrets.token_hex(2)}"
    sdir.mkdir(parents=True)
    deck = bundle_images(deck, base_dir, sdir)
    token = secrets.token_urlsafe(16)
    local = f"http://127.0.0.1:{PORT}/s/{token}"
    public, via = public_base()
    remote = f"{public}/s/{token}" if public else None
    thread, cli = t3_target(args.deliver)
    write_atomic(sdir / "deck.json", json.dumps(deck, ensure_ascii=False, indent=2))
    write_atomic(sdir / "session.json", json.dumps({
        "token": token, "local_url": local, "public_url": remote, "public_via": via,
        "created": time.time(), "expires": time.time() + args.ttl,
        "thread_id": thread, "t3_cli": cli, "t3_home": os.environ.get("T3CODE_HOME") or None,
    }, indent=2))
    endpoints = [remote, local] if remote else [local]
    write_atomic(sdir / "inline.html", build_html(deck, endpoints, False))
    if args.open:
        webbrowser.open(local)
    out = {
        "session": str(sdir),
        "url": remote or local,
        "local_url": local,
        "reachable_from_other_devices": bool(remote),
        "inline_html": str(sdir / "inline.html"),
        "height": FRAME_HEIGHT,
        "cards": stats["cards"],
        "delivery": "thread" if thread else "wait",
        "wait": f"{py_cmd()} wait {shlex.quote(str(sdir)) if not IS_WINDOWS else subprocess.list2cmdline([str(sdir)])}",
    }
    if not remote:
        out["note"] = ("Only this machine can reach the deck. For phones and other devices run "
                       f"`{py_cmd()} expose` once (Tailscale) or set SWIPE_PUBLIC_URL.")
    print(json.dumps(out, indent=2))


def cmd_wait(args):
    sdir = session_dir(args.session)
    deadline = time.time() + args.timeout
    while session_status(sdir) == "open" and time.time() < deadline:
        time.sleep(0.4)
    status = session_status(sdir)
    if status in ("discarded", "expired"):
        print(f"Deck was {status.upper()}: no answers were given. Do not act on it.")
        sys.exit(4)
    result = sdir / "result.json"
    if result.exists():
        payload = read_json(result)
        print(payload["result"]["summary"])
        print(f"\nFull result: {result}")
        if (sdir / "delivered").exists():
            print("(These answers were also sent into the thread as a message; act on them once.)")
        return
    progress = read_json(sdir / "progress.json")
    if progress:
        print("No final answer yet. Progress so far (not sent):")
        print(progress["result"]["summary"])
    else:
        print("No answer yet; the deck has not been touched.")
    meta = read_json(sdir / "session.json", {})
    if not hub_health():
        ensure_hub()  # the hub idled out or the machine restarted; bring it back for the open deck
    print(f"\nStill open at {meta.get('public_url') or meta.get('local_url')} : run wait again to keep listening.")
    sys.exit(3)


def cmd_discard(args):
    """Reject a deck: mark it discarded (unless already answered). Open pages notice within seconds."""
    sdir = session_dir(args.session)
    if session_status(sdir) == "answered":
        print("answered (nothing to discard; answers kept)")
    else:
        write_atomic(sdir / "discarded", time.strftime("%H:%M:%S"))
        print("discarded")


def cmd_status(args):
    print(session_status(session_dir(args.session)))


def cmd_doctor(args):
    health = hub_health()
    public, via = public_base()
    exe = tailscale_bin()
    ts = tailscale("status", "--json") if exe else None
    self_name = None
    if ts:
        try:
            self_name = (json.loads(ts.stdout).get("Self") or {}).get("DNSName", "").rstrip(".") or None
        except ValueError:
            pass
    report = {
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "home": str(HOME),
        "port": PORT,
        "hub": "running" if health and not health.get("foreign") else "port taken by another app"
               if health else "not running (starts with the next deck)",
        "public_url": public,
        "public_via": via,
        "tailscale": exe or None,
        "tailscale_host": self_name,
    }
    if not public:
        report["next_step"] = (f"run `{py_cmd()} expose` to publish the hub on your tailnet"
                               if self_name else
                               "install Tailscale (or set SWIPE_PUBLIC_URL to an HTTPS address that proxies "
                               f"to 127.0.0.1:{PORT}) so phones and other machines can reach decks")
    print(json.dumps(report, indent=2))


def cmd_expose(args):
    if not tailscale_bin():
        fail("tailscale is not installed; install it or set SWIPE_PUBLIC_URL instead")
    existing = tailscale_serve_url()
    if existing:
        print(f"already exposed: {existing}")
        return
    out = tailscale("serve", "--bg", f"--https={args.https}", f"http://127.0.0.1:{PORT}", timeout=20)
    if not out:
        fail(f"`tailscale serve --bg --https={args.https} http://127.0.0.1:{PORT}` failed; "
             "HTTPS certificates must be enabled for the tailnet (admin console > DNS)")
    url = tailscale_serve_url()
    print(f"exposed on the tailnet: {url}" if url else out.stdout.strip())


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("validate"); p.add_argument("deck"); p.set_defaults(fn=cmd_validate)
    p = sub.add_parser("start"); p.add_argument("deck"); p.add_argument("--open", action="store_true")
    p.add_argument("--ttl", type=int, default=24 * 3600)
    p.add_argument("--deliver", choices=["auto", "thread", "wait"], default="auto",
                   help="thread: push answers into this T3 thread; wait: read them with `wait`")
    p.set_defaults(fn=cmd_start)
    p = sub.add_parser("wait"); p.add_argument("session"); p.add_argument("--timeout", type=int, default=1500)
    p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("discard", aliases=["stop"]); p.add_argument("session"); p.set_defaults(fn=cmd_discard)
    p = sub.add_parser("status"); p.add_argument("session"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("doctor"); p.set_defaults(fn=cmd_doctor)
    p = sub.add_parser("expose"); p.add_argument("--https", type=int, default=8443); p.set_defaults(fn=cmd_expose)
    p = sub.add_parser("_hub"); p.set_defaults(fn=lambda a: run_hub())
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
