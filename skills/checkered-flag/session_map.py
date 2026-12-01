#!/usr/bin/env python3
"""Checkered flag: render a Claude Code session transcript as a self-contained HTML session map.

Reads ~/.claude/projects/<project>/<session>.jsonl (+ subagents/), dedupes API calls,
tracks context size per call and tool calls/results/errors, then reduces everything to
a handful of ranked insights, each with a copy-paste prompt that changes the behaviour. No third-party dependencies.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

PROJECTS_DIR = Path.home() / ".claude" / "projects"
DEFAULT_OUT_DIR = Path.home() / ".claude" / "checkered-flag"

# Fixed categorical order (dataviz reference palette). Red is reserved for errors/flags.
CATEGORIES = [
    ("read", "Read / search", "#2a78d6", "#3987e5"),
    ("shell", "Shell", "#eb6834", "#d95926"),
    ("edit", "Edit / write", "#1baf7a", "#199e70"),
    ("agent", "Agents / skills", "#eda100", "#c98500"),
    ("mcp", "MCP", "#e87ba4", "#d55181"),
    ("web", "Web", "#008300", "#008300"),
    ("other", "Other tools", "#6250d6", "#9085e9"),
    ("none", "Text only", "#9a9890", "#6f6e68"),
]
STATUS_RED = ("#e34948", "#e66767")
POLL_WORDS = re.compile(r"\b(wait|poll|until|sleep|yield|monitor|watch|idle|hold|check again|retry|background)\b", re.I)


# $ per million tokens: (input, output, cache read). Claude API rate card as cached 2026-10-06; unlisted models are reported, not guessed.
PRICES = {
    "claude-fable-5-1": (10.0, 50.0, 0.25), "claude-mythos-5-1": (10.0, 50.0, 0.25),
    "claude-fable-5": (10.0, 50.0, 1.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50), "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-opus-4-7": (5.0, 25.0, 0.50), "claude-opus-4-6": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.20), "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01), "claude-haiku-4-5": (1.0, 5.0, 0.10),
}
HAIKU_55_LONG = (0.50, 2.50, 0.05)  # claude-haiku-5-5 prompts above 100k tokens
FAST_MODE_2X = {"claude-opus-5-5", "claude-opus-5"}
SELF_MARKER = "checkered-flag digest"
SELF_RE = re.compile(r"<command-name>/?checkered-flag</command-name>|\A\s*/checkered-flag\b")


def norm_model(m: str | None) -> str:
    return re.sub(r"-\d{8}$", "", m or "")


def usage_fields(u: dict) -> dict:
    cc = u.get("cache_creation") or {}
    created = u.get("cache_creation_input_tokens", 0) or 0
    cc1, cc5 = cc.get("ephemeral_1h_input_tokens", 0) or 0, cc.get("ephemeral_5m_input_tokens", 0) or 0
    if cc1 + cc5 == 0:
        cc5 = created
    return {"input": u.get("input_tokens", 0) or 0, "cache_read": u.get("cache_read_input_tokens", 0) or 0,
            "cache_create": created, "cc1": cc1, "cc5": cc5, "output": u.get("output_tokens", 0) or 0,
            "thinking": (u.get("output_tokens_details") or {}).get("thinking_tokens", 0) or 0,
            "fast": 1 if u.get("speed") == "fast" else 0}


def price_call(c: dict) -> dict | None:
    """Dollar cost split by token type for one API call, or None when the model has no rate on file."""
    m = norm_model(c.get("model"))
    rate = PRICES.get(m)
    if rate is None:
        return None
    if m == "claude-haiku-5-5" and c["context"] > 100_000:
        rate = HAIKU_55_LONG
    pin, pout, pread = rate
    mult = 2.0 if c.get("fast") and m in FAST_MODE_2X else 1.0
    parts = {"input": c["input"] * pin, "cache_read": c["cache_read"] * pread,
             "cache_write": (c["cc5"] * 1.25 + c["cc1"] * 2.0) * pin, "output": c["output"] * pout}
    return {k: v * mult / 1e6 for k, v in parts.items()}


def categorize(tool: str) -> str:
    if tool.startswith("mcp__"):
        return "mcp"
    if tool in {"Read", "Grep", "Glob", "LS", "ToolSearch", "ReadMcpResourceTool", "ListMcpResourcesTool"}:
        return "read"
    if tool in {"Bash", "BashOutput", "KillShell", "Monitor"}:
        return "shell"
    if tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:
        return "edit"
    if tool in {"Agent", "Task", "Skill", "SendMessage", "Workflow", "TaskStop", "ListAgents"}:
        return "agent"
    if tool in {"WebFetch", "WebSearch"}:
        return "web"
    return "other"


def project_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def parse_ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def resolve_transcript(args) -> Path:
    if args.session and (p := Path(args.session)).suffix == ".jsonl" and p.exists():
        return p
    proj_dir = PROJECTS_DIR / project_slug(args.project or os.getcwd())
    sid = args.session or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if sid:
        if (proj_dir / f"{sid}.jsonl").exists():
            return proj_dir / f"{sid}.jsonl"
        cands = list(PROJECTS_DIR.glob(f"*/{sid}.jsonl"))
        if cands:
            return cands[0]
        sys.exit(f"session {sid} not found under {PROJECTS_DIR}")
    files = sorted(proj_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        sys.exit(f"no transcripts in {proj_dir}")
    return files[0]


def iter_lines(path: Path):
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def input_fingerprint(tool: str, inp: dict) -> str:
    if tool == "Bash":
        key = inp.get("command", "")
    elif tool in {"Read", "Edit", "Write", "MultiEdit"}:
        key = inp.get("file_path", "") + "|" + inp.get("old_string", "")[:200]
    else:
        key = json.dumps(inp, sort_keys=True)[:2000]
    return hashlib.sha1(f"{tool}:{key}".encode()).hexdigest()[:12]


def short_input(tool: str, inp: dict) -> str:
    if tool == "Bash":
        s = inp.get("description") or inp.get("command", "")
    elif "file_path" in inp:
        s = inp["file_path"]
    elif "pattern" in inp:
        s = inp["pattern"]
    elif "prompt" in inp:
        s = inp["prompt"]
    elif "skill" in inp:
        s = inp["skill"]
    else:
        s = json.dumps(inp)
    s = str(s).replace("\n", " ")
    return s[:120] + ("…" if len(s) > 120 else "")


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") for c in content if isinstance(c, dict))
    return ""


# ---------------------------------------------------------------- parsing
def analyze(path: Path, args):
    calls: dict[str, dict] = {}
    order: list[str] = []
    results: dict[str, dict] = {}
    prompts: list[dict] = []
    markers: list[dict] = []
    meta = {"cwd": None, "branch": None, "session": path.stem, "first_ts": None, "last_ts": None}
    tool_use_ts: dict[str, float] = {}

    for o in iter_lines(path):
        t = o.get("type")
        ts = parse_ts(o.get("timestamp"))
        if ts:
            meta["first_ts"] = ts if meta["first_ts"] is None else min(meta["first_ts"], ts)
            meta["last_ts"] = ts if meta["last_ts"] is None else max(meta["last_ts"], ts)
        meta["cwd"] = meta["cwd"] or o.get("cwd")
        meta["branch"] = meta["branch"] or o.get("gitBranch")

        if t == "assistant":
            if o.get("isSidechain"):
                continue
            m = o.get("message") or {}
            if m.get("model") == "<synthetic>":
                continue
            mid = m.get("id") or o.get("uuid")
            if mid not in calls:
                u = m.get("usage") or {}
                calls[mid] = {
                    "id": mid, "ts": ts, "model": m.get("model"), **usage_fields(u),
                    "tools": [], "text_chars": 0, "prompt_idx": max(len(prompts) - 1, 0),
                }
                order.append(mid)
            c = calls[mid]
            for key, val in usage_fields(m.get("usage") or {}).items():
                c[key] = max(c.get(key, 0), val)
            if ts and c["ts"]:
                c["ts"] = min(c["ts"], ts)
            for block in m.get("content") or []:
                bt = block.get("type")
                if bt == "tool_use":
                    tool = block.get("name", "?")
                    inp = block.get("input") or {}
                    c["tools"].append({"id": block.get("id"), "name": tool, "cat": categorize(tool),
                                       "fp": input_fingerprint(tool, inp), "label": short_input(tool, inp)})
                    if ts:
                        tool_use_ts[block.get("id")] = ts
                elif bt == "text":
                    txt = block.get("text", "")
                    c["text_chars"] += len(txt)
                    if len(c.get("text", "")) < 240:
                        c["text"] = (c.get("text", "") + " " + txt.strip().replace("\n", " ")).strip()[:240]
        elif t == "user":
            m = o.get("message") or {}
            content = m.get("content")
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        txt = result_text(b.get("content"))
                        results[b.get("tool_use_id")] = {"ts": ts, "error": bool(b.get("is_error")), "chars": len(txt),
                                                         "snippet": txt[:160].replace("\n", " ")}
            elif not o.get("isMeta"):
                txt = content if isinstance(content, str) else result_text(content)
                if o.get("isCompactSummary") or txt.startswith("This session is being continued"):
                    continue
                if txt.strip():
                    prompts.append({"ts": ts, "text": txt.strip()[:400] + ("…" if len(txt.strip()) > 400 else ""), "call_idx": len(order), "self": bool(SELF_RE.search(txt))})
        elif t == "system":
            st = o.get("subtype")
            if st == "compact_boundary":
                cm = o.get("compactMetadata") or {}
                markers.append({"kind": "compact", "ts": ts, "call_idx": len(order),
                                "pre_tokens": cm.get("preTokens") or 0, "trigger": cm.get("trigger")})
            elif st == "api_error":
                err = o.get("error") or {}
                markers.append({"kind": "api_error", "ts": ts, "call_idx": len(order),
                                "text": str(err.get("message") or err.get("formatted") or "")[:120]})

    subagents, sub_calls = [], []
    sub_dir = path.with_suffix("") / "subagents"
    if sub_dir.is_dir():
        for sp in sorted(sub_dir.glob("*.jsonl")):
            agg = {"id": sp.stem, "calls": 0, "output": 0, "first_ts": None, "last_ts": None, "task": "", "cost": 0.0, "models": {}, "self": False}
            scalls: dict[str, dict] = {}
            for o in iter_lines(sp):
                ts = parse_ts(o.get("timestamp"))
                if ts:
                    agg["first_ts"] = ts if agg["first_ts"] is None else min(agg["first_ts"], ts)
                    agg["last_ts"] = ts if agg["last_ts"] is None else max(agg["last_ts"], ts)
                if o.get("type") == "assistant":
                    m = o.get("message") or {}
                    if m.get("model") == "<synthetic>":
                        continue
                    d = scalls.setdefault(m.get("id") or o.get("uuid"), {"model": m.get("model")})
                    for key, val in usage_fields(m.get("usage") or {}).items():
                        d[key] = max(d.get(key, 0), val)
                elif o.get("type") == "user" and not agg["task"]:
                    c = (o.get("message") or {}).get("content")
                    text = c if isinstance(c, str) else result_text(c)
                    agg["task"] = text[:120] or " "
                    agg["self"] = SELF_MARKER in text[:4000]
            for d in scalls.values():
                d["context"] = d["input"] + d["cache_read"] + d["cache_create"]
                pc = price_call(d)
                model = norm_model(d["model"])
                agg["calls"] += 1
                agg["output"] += d["output"]
                agg["models"][model] = agg["models"].get(model, 0) + 1
                agg["cost"] += sum(pc.values()) if pc else 0.0
                sub_calls.append({"model": model, "parts": pc, "self": agg["self"]})
            subagents.append(agg)

    rows = []
    for i, mid in enumerate(order):
        c = calls[mid]
        c["idx"] = i
        c["context"] = c["input"] + c["cache_read"] + c["cache_create"]
        for tc in c["tools"]:
            r = results.get(tc["id"]) or {}
            tc["error"], tc["chars"], tc["snippet"] = r.get("error", False), r.get("chars", 0), r.get("snippet", "")
            t0, t1 = tool_use_ts.get(tc["id"]), r.get("ts")
            tc["dur"] = round(t1 - t0, 1) if (t0 and t1) else None
        cats = Counter(tc["cat"] for tc in c["tools"])
        c["cat"] = cats.most_common(1)[0][0] if cats else "none"
        c["errors"] = sum(1 for tc in c["tools"] if tc["error"])
        c["delta"] = c["context"] - rows[-1]["context"] if rows else c["context"]
        c["cache_miss"] = i > 0 and c["cache_read"] == 0 and c["cache_create"] >= 20000
        c["cost_parts"] = price_call(c)
        c["cost"] = sum(c["cost_parts"].values()) if c["cost_parts"] else None
        rows.append(c)

    # Wall time per call: model generation + tool runs, i.e. until the next call of the same prompt.
    # The last call of a prompt is followed by user think time, so fall back to its longest tool run.
    for i, r in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        tool_secs = max((tc["dur"] or 0) for tc in r["tools"]) if r["tools"] else 0
        if nxt and nxt["prompt_idx"] == r["prompt_idx"] and nxt["ts"] and r["ts"]:
            r["secs"] = max(0.0, nxt["ts"] - r["ts"])
        else:
            r["secs"] = tool_secs or None

    # The map should not include its own run: cut at the last /checkered-flag prompt, else the last Skill call for it.
    cut = next((p["call_idx"] for p in reversed(prompts) if p.get("self")), None)
    if cut is None:
        cut = next((r["idx"] for r in reversed(rows) for tc in r["tools"] if tc["name"] == "Skill" and tc["label"] == "checkered-flag"), None)
    self_run = None
    if cut and cut < len(rows) and not args.include_self:
        tail = rows[cut:]
        self_run = {"calls": len(tail), "cost": sum(r["cost"] or 0 for r in tail)}
        rows = rows[:cut]
        prompts = [p for p in prompts if p["call_idx"] < cut]
        markers = [mk for mk in markers if mk["call_idx"] < cut]
        meta["last_ts"] = rows[-1]["ts"] or meta["last_ts"]
    for i, p in enumerate(prompts):
        p["cost"] = sum((r["cost"] or 0) for r in rows if r["prompt_idx"] == i)
    own = [sc for sc in sub_calls if sc["self"]]
    if own and not args.include_self:
        self_run = self_run or {"calls": 0, "cost": 0.0}
        self_run["calls"] += len(own)
        self_run["cost"] += sum(sum(sc["parts"].values()) for sc in own if sc["parts"])
        sub_calls = [sc for sc in sub_calls if not sc["self"]]
        subagents = [a for a in subagents if not a["self"]]

    return {"meta": meta, "rows": rows, "prompts": prompts, "markers": markers, "subagents": subagents,
            "sub_calls": sub_calls, "self_run": self_run}


# ---------------------------------------------------------------- insights
def fmt_dur(s: float | None) -> str:
    if s is None:
        return "–"
    if s < 60:
        return f"{s:.0f}s"
    if s < 3600:
        return f"{s/60:.0f}m"
    return f"{s/3600:.1f}h"


def fmt_k(n: int | float) -> str:
    n = int(n)
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    return f"{n/1000:.0f}k" if n >= 10000 else f"{n/1000:.1f}k" if n >= 1000 else str(n)


def _span(rows, a, b):
    """Cost of calls a..b inclusive: wall time, output tokens, context tokens billed."""
    seg = rows[a:b + 1]
    t0 = next((r["ts"] for r in seg if r["ts"]), None)
    t1 = next((r["ts"] for r in reversed(seg) if r["ts"]), None)
    last_result = max((tc["dur"] or 0) for tc in seg[-1]["tools"]) if seg[-1]["tools"] else 0
    return {"calls": len(seg), "secs": (t1 - t0 + last_result) if (t0 and t1) else None,
            "output": sum(r["output"] for r in seg), "context": sum(r["context"] for r in seg)}


def _q(s: str, n: int = 90) -> str:
    """Quote a label or prompt for use inside a copyable prompt."""
    s = re.sub(r"\s+", " ", str(s or "")).replace("`", "'").strip()
    return s[:n].rstrip() + ("…" if len(s) > n else "")


RULE, NOW = "Add to CLAUDE.md", "Paste in your next session"


def stuck_prompt(kind: str, labels: list[str]) -> tuple[str, str]:
    """A copy-paste prompt that changes the behaviour behind a stuck episode, and where to paste it."""
    eg = ", ".join(f"`{_q(l, 70)}`" for l in labels[:2] if l) or "the command"
    if kind == "errors":
        return NOW, ("Review the tool failures in this session and determine whether they were resolved. "
                     "If a blocker remains, explain its cause and take the smallest useful next step. "
                     "Before retrying, change the failing input or approach; ask me only if you need a decision or access. "
                     "If already resolved, say so and make no changes.")
    if kind == "polling":
        return RULE, ("When waiting for an operation, prefer its completion notification or a supported bounded wait. "
                      "If polling is necessary, use a sensible interval and a timeout. "
                      "Do not repeat status checks unless they can change the next action.")
    if kind == "repeat":
        return RULE, (f"Don't re-run a command whose output you already have. If you need {eg} more than once, run it once, "
                      f"save the output to a file under /tmp, and grep or read line ranges from that file afterwards.")
    return RULE, (f"When you need to understand code before changing it, don't read files one by one in the main context "
                  f"(this session spent a long stretch on {eg} with nothing said or edited). Hand the question to an Explore subagent, "
                  f"have it return only the relevant file:line references and a conclusion of at most 10 lines, then act on that. "
                  f"If the question itself is unclear, ask me first.")


def build_insights(data, args):
    rows, markers = data["rows"], data["markers"]
    insights = []
    if not rows:
        return insights

    # 1. Stuck episodes: runs of calls that neither edit anything nor talk to the user.
    def no_progress(r):
        return bool(r["tools"]) and r["cat"] in {"read", "shell", "mcp"} and not any(tc["cat"] == "edit" for tc in r["tools"]) and r["text_chars"] < 80
    runs, cur = [], []
    for r in rows:
        if no_progress(r):
            cur.append(r["idx"])
        else:
            if len(cur) >= args.churn:
                runs.append(cur)
            cur = []
    if len(cur) >= args.churn:
        runs.append(cur)
    episodes = []
    for run in runs:
        a, b = run[0], run[-1]
        seg = rows[a:b + 1]
        tools = [tc for r in seg for tc in r["tools"]]
        errors = sum(tc["error"] for tc in tools)
        fps = Counter(tc["fp"] for tc in tools)
        repeat_fp, repeat_n = fps.most_common(1)[0]
        labels = Counter(tc["label"] for tc in tools)
        top_labels = [l for l, _ in labels.most_common(2)]
        polling = sum(n for l, n in labels.items() if POLL_WORDS.search(l)) >= len(tools) * 0.5
        cost = _span(rows, a, b)
        score = cost["calls"] + errors * 3 + (repeat_n if repeat_n >= 3 else 0) * 2 + (cost["secs"] or 0) / 120
        if errors >= 2:
            kind, what = "errors", f"{errors} tool errors while retrying"
        elif polling:
            kind, what = "polling", f"polled the same thing {repeat_n}×" if repeat_n >= 3 else "polled in a loop"
        elif repeat_n >= 3:
            kind, what = "repeat", f"ran the same {tools[0]['name']} input {repeat_n}×"
        else:
            kind, what = "churn", f"{cost['calls']} read/shell calls with no edit and nothing said to the user"
        paste, prompt = stuck_prompt(kind, top_labels)
        episodes.append({"kind": kind, "start": a, "end": b, "score": score, "cost": cost,
                         "title": f"{cost['calls']} calls ({fmt_dur(cost['secs'])}): {what}",
                         "where": " · ".join(top_labels), "paste": paste, "prompt": prompt})
    # One card per kind of stuck behaviour, so four polling loops read as one lesson.
    by_kind = defaultdict(list)
    for e in episodes:
        by_kind[e["kind"]].append(e)
    for kind, eps in by_kind.items():
        eps.sort(key=lambda e: -e["score"])
        if len(eps) == 1:
            insights.append(eps[0])
            continue
        big = eps[0]
        cost = {"calls": sum(e["cost"]["calls"] for e in eps), "secs": sum((e["cost"]["secs"] or 0) for e in eps),
                "output": sum(e["cost"]["output"] for e in eps), "context": sum(e["cost"]["context"] for e in eps)}
        where = Counter()
        for e in eps:
            where.update(e["where"].split(" · "))
        ranges = ", ".join(f"#{e['start']}–{e['end']}" for e in eps[:5]) + (" …" if len(eps) > 5 else "")
        noun = {"polling": "polling loops", "repeat": "repeated-call loops", "errors": "retry-after-error loops", "churn": "exploration stretches"}[kind]
        insights.append({"kind": kind, "start": big["start"], "end": big["end"], "score": sum(e["score"] for e in eps), "cost": cost,
                         "idxs": [i for e in eps for i in range(e["start"], e["end"] + 1)],
                         "title": f"{len(eps)} {noun} ate {cost['calls']} calls ({fmt_dur(cost['secs'])}); the longest was {big['cost']['calls']} calls at #{big['start']}–{big['end']}",
                         "where": " · ".join(l for l, _ in where.most_common(3)) + f"  ({ranges})", "paste": big["paste"], "prompt": big["prompt"]})

    # 2. Context spikes: the single tool results that blew up the context the most.
    spikes = []
    for r in rows[1:]:
        if r["delta"] >= args.spike:
            prev = rows[r["idx"] - 1]
            src = max(prev["tools"], key=lambda t: t["chars"], default=None)
            if src:
                spikes.append({"kind": "spike", "start": r["idx"], "end": r["idx"], "score": r["delta"],
                               "cost": {"calls": 1, "secs": None, "output": 0, "context": r["delta"]},
                               "title": f"One tool result added +{fmt_k(r['delta'])} tokens to the context",
                               "where": f"{src['name']}: {src['label']} ({fmt_k(src['chars'])} chars)",
                               "paste": RULE,
                               "prompt": (f"Keep large output out of the context: every later call pays for it again. For commands like "
                                          f"`{_q(src['label'], 70)}`, pipe through `| tail -n 80` or `| grep -n <pattern>`, read files with "
                                          f"offset/limit, and send anything over ~200 lines to a subagent that returns a short summary.")})
    spikes.sort(key=lambda s: -s["score"])
    insights += spikes[:args.max_spikes]

    # 3. Cache misses: the whole prompt re-written to the cache.
    misses = [r for r in rows if r["cache_miss"]]
    if len(misses) >= 2:
        toks = sum(r["cache_create"] for r in misses)
        gaps = []
        for r in misses:
            p = rows[r["idx"] - 1]
            if r["ts"] and p["ts"]:
                gaps.append(r["ts"] - p["ts"])
        long_gaps = sum(1 for g in gaps if g > 3600)
        cause = f"{long_gaps} of them followed a pause over an hour (cache TTL)" if long_gaps else "none followed a long pause; the cause is not established by this transcript"
        insights.append({"kind": "cache", "start": misses[0]["idx"], "end": misses[-1]["idx"], "score": toks / 1000,
                         "idxs": [r["idx"] for r in misses],
                         "cost": {"calls": len(misses), "secs": None, "output": 0, "context": toks},
                         "title": f"{len(misses)} prompt-cache misses re-wrote {fmt_k(toks)} tokens",
                         "where": cause,
                         "paste": NOW,
                         "prompt": ("I'm about to take a break (or change MCP servers). Write a handoff to `.claude/handoff.md`: the goal, what is done, "
                                    "decisions and why, open questions, and the exact next step, in under 40 lines. "
                                    "I'll start a fresh session with: \"Read .claude/handoff.md and continue from the next step.\"")})

    # 4. Compactions.
    for mk in markers:
        if mk["kind"] == "compact":
            insights.append({"kind": "compact", "start": mk["call_idx"], "end": mk["call_idx"], "score": mk["pre_tokens"] / 1000,
                             "cost": {"calls": 0, "secs": None, "output": 0, "context": mk["pre_tokens"]},
                             "title": f"Context compacted at {fmt_k(mk['pre_tokens'])} tokens ({mk['trigger']})",
                             "where": f"before call #{mk['call_idx']}",
                             "paste": RULE,
                             "prompt": ("Keep a running task log in `.claude/notes/<task>.md`: after each milestone, record decisions, files touched "
                                        "and the next step. When the context passes ~60% of the window, tell me, so we can start a fresh "
                                        "session from that log instead of compacting.")})

    # 5. Where the output budget went: the prompt that consumed the most.
    by_prompt = defaultdict(lambda: {"calls": 0, "output": 0})
    for r in rows:
        by_prompt[r["prompt_idx"]]["calls"] += 1
        by_prompt[r["prompt_idx"]]["output"] += r["output"]
    total_out = sum(r["output"] for r in rows) or 1
    if len(by_prompt) >= 3:
        pi, v = max(by_prompt.items(), key=lambda kv: kv[1]["output"])
        if v["output"] / total_out >= 0.4 and pi < len(data["prompts"]):
            p = data["prompts"][pi]
            insights.append({"kind": "budget", "start": p["call_idx"], "end": rows[-1]["idx"] if pi + 1 >= len(data["prompts"]) else data["prompts"][pi + 1]["call_idx"] - 1,
                             "score": v["output"] / 1000, "cost": {"calls": v["calls"], "secs": None, "output": v["output"], "context": 0},
                             "title": f"One prompt consumed {v['output'] * 100 // total_out}% of all output tokens ({v['calls']} calls)",
                             "where": p["text"], "paste": NOW,
                             "prompt": (f"Delegate this to a subagent and keep only its summary in our context:\n\n"
                                        f"> {_q(p['text'], 300)}\n\n"
                                        f"Have it report what it changed or found in at most 15 lines.")})

    insights.sort(key=lambda i: -i["score"])
    for n, i in enumerate(insights, 1):
        i["n"] = n
        i.setdefault("idxs", list(range(i["start"], i["end"] + 1)))
        seg = [rows[ix] for ix in i["idxs"] if ix < len(rows)]
        if i["kind"] in {"spike", "compact"}:
            i["dollars"] = None
        elif i["kind"] == "cache":
            i["dollars"] = sum((r["cost_parts"] or {}).get("cache_write", 0) for r in seg)
        else:
            i["dollars"] = sum((r["cost"] or 0) for r in seg)
    return insights


def build_cost(data) -> dict:
    parts = {"input": 0.0, "cache_read": 0.0, "cache_write": 0.0, "output": 0.0}
    by_model: dict[str, dict] = {}
    unpriced: Counter = Counter()
    totals = {"main": 0.0, "sub": 0.0}

    def add(model, pc, key):
        if not model:
            return
        if pc is None:
            unpriced[model] += 1
            return
        total = sum(pc.values())
        for k, v in pc.items():
            parts[k] += v
        b = by_model.setdefault(model, {"model": model, "calls": 0, "cost": 0.0})
        b["calls"] += 1
        b["cost"] += total
        totals[key] += total

    for r in data["rows"]:
        add(norm_model(r["model"]), r["cost_parts"], "main")
    for sc in data["sub_calls"]:
        add(sc["model"], sc["parts"], "sub")
    return {"cost_total": totals["main"] + totals["sub"], "cost_main": totals["main"], "cost_sub": totals["sub"], "cost_parts": parts,
            "by_model": sorted(by_model.values(), key=lambda b: -b["cost"]),
            "unpriced": [{"model": m, "calls": n} for m, n in unpriced.most_common()]}


def fmt_usd(n: float) -> str:
    return "$0" if n <= 0 else "<$0.01" if n < 0.005 else f"${n:,.0f}" if n >= 100 else f"${n:.2f}"


def summarize(data, insights) -> dict:
    rows = data["rows"]
    tools = [tc for r in rows for tc in r["tools"]]
    meta = data["meta"]
    stuck = [i for i in insights if i["kind"] in {"errors", "polling", "repeat", "churn"}]
    return {
        "api_calls": len(rows), "tool_calls": len(tools), "tool_errors": sum(tc["error"] for tc in tools),
        "peak_context": max((r["context"] for r in rows), default=0),
        "output_tokens": sum(r["output"] for r in rows),
        "context_tokens": sum(r["context"] for r in rows),
        "stuck_calls": sum(i["cost"]["calls"] for i in stuck),
        "stuck_secs": sum((i["cost"]["secs"] or 0) for i in stuck),
        "stuck_context": sum(i["cost"]["context"] for i in stuck),
        "duration": (meta["last_ts"] - meta["first_ts"]) if meta["first_ts"] and meta["last_ts"] else None,
        "models": sorted({r["model"] for r in rows if r["model"]}),
        "tool_mix": Counter(tc["name"] for tc in tools).most_common(6),
        "prompts": len(data["prompts"]), "compactions": sum(1 for m in data["markers"] if m["kind"] == "compact"),
        "subagents": len(data["subagents"]),
        "stuck_cost": sum((rows[ix]["cost"] or 0) for ix in {ix for i in stuck for ix in i["idxs"]} if ix < len(rows)),
        **build_cost(data),
    }


def review_brief(data, summary, insights):
    """Conservative workflow triage; telemetry cannot establish task success."""
    labels = {
        "errors": ("Review repeated tool failures", "Check whether these failures were resolved. Change the approach only if the same blocker persists."),
        "polling": ("Reduce repeated status checks", "If these checks added no new information, use a completion notification or a supported bounded wait."),
        "repeat": ("Check repeated identical calls", "Reuse prior results when inputs are unchanged; keep repeats that verify a real state change."),
    }
    candidates = [i for i in insights if i["kind"] in labels]
    candidates.sort(key=lambda i: (i["kind"] == "errors", i.get("dollars") or 0, i["cost"]["calls"]), reverse=True)
    actions = []
    for i in candidates[:3]:
        title, guidance = labels[i["kind"]]
        actions.append({**i, "heading": title, "guidance": guidance})
    if not summary["api_calls"]:
        state, title, guidance = "unknown", "Not enough data to assess", "No recorded API calls were found. Check the selected transcript before drawing conclusions."
    elif actions:
        state, title = "review", f"{len(actions)} follow-up{'s' if len(actions) != 1 else ''} worth a look"
        guidance = "Review the patterns below. They may be resolved already; no workflow change is automatic."
    else:
        state, title = "clear", "No workflow follow-up indicated"
        guidance = "No sustained retry pattern was detected. Routine observations alone do not call for a workflow change."
    return {"state": state, "title": title, "guidance": guidance, "actions": actions,
            "observations": [i for i in insights if i not in candidates[:3]]}


def print_summary(data, summary, insights, out: Path):
    brief = review_brief(data, summary, insights)
    print(f"🏁 {brief['title']}")
    print(brief["guidance"])
    print(f"{fmt_dur(summary['duration'])} elapsed · {summary['api_calls']} calls · ~{fmt_usd(summary['cost_total'])} at API list prices" + (" (partial; some models unpriced)" if summary["unpriced"] else ""))
    print("Workflow signals only; task completion is not verified.")
    for i in brief["actions"]:
        print(f"\n{i['heading']}: {i['guidance']}")
        print(f"{i['paste']}:\n```text\n{i['prompt']}\n```")
    print(f"Report: {out}")


# ---------------------------------------------------------------- HTML
def render_html(data, summary, insights) -> str:
    keep = {"idx", "ts", "model", "cost", "context", "cache_read", "cache_create", "input", "output", "cat", "errors", "delta", "cache_miss",
            "text_chars", "text", "secs", "prompt_idx"}
    payload = {
        "meta": data["meta"], "summary": summary, "insights": insights, "brief": review_brief(data, summary, insights),
        "rows": [{k: v for k, v in r.items() if k in keep} | {"tools": [{"name": tc["name"], "label": tc["label"], "error": tc["error"], "dur": tc["dur"], "chars": tc["chars"], "snippet": tc["snippet"]} for tc in r["tools"]]} for r in data["rows"]],
        "prompts": data["prompts"], "markers": data["markers"], "subagents": data["subagents"], "self_run": data["self_run"],
        "categories": [{"key": k, "label": l, "light": a, "dark": b} for k, l, a, b in CATEGORIES],
        "red": {"light": STATUS_RED[0], "dark": STATUS_RED[1]},
    }
    js_data = json.dumps(payload, separators=(",", ":")).replace("</", "<\\/")
    return TEMPLATE.replace("__TITLE__", html.escape(f"Checkered flag · {data['meta']['session'][:8]}")).replace("__DATA__", js_data)


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>__TITLE__</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--surface-1:var(--background,#fcfcfb);--surface-2:var(--card,#f1f0ec);--surface-3:#e8e7e2;--line:var(--border,#dddcd6);--grid:var(--border,#e8e7e2);--text-primary:var(--foreground,#0b0b0b);--text-secondary:var(--muted-foreground,#52514e);--red:#e34948;--amber:#eda100}
@media(prefers-color-scheme:dark){:root{--surface-1:var(--background,#1a1a19);--surface-2:var(--card,#242423);--surface-3:#2e2e2c;--line:var(--border,#3a3a38);--grid:var(--border,#2c2c2a);--text-primary:var(--foreground,#f0efec);--text-secondary:var(--muted-foreground,#c3c2b7);--red:#e66767;--amber:#c98500}}
*{box-sizing:border-box}body{margin:0;background:var(--surface-1);color:var(--text-primary);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif}
main{max-width:1200px;margin:0 auto;padding:24px 28px 60px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:13px;margin:32px 0 10px;color:var(--text-secondary);font-weight:600;letter-spacing:.04em;text-transform:uppercase}
.sub{color:var(--text-secondary);font-size:13px}.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-top:18px}
.tile{background:var(--surface-2);border-radius:8px;padding:10px 12px}.tile .v{font-size:22px;font-weight:600}.tile .l{font-size:12px;color:var(--text-secondary)}
.legend{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;font-size:12px;color:var(--text-secondary);margin:6px 0 8px}.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--text-secondary)}.legend i.ring{background:none;border:2px solid var(--amber)}.legend i.err{background:var(--red);width:5px;height:5px;margin:0 2px}.legend .sep{width:1px;height:14px;background:var(--line)}
.scroll{overflow:hidden;border:1px solid var(--line);border-radius:8px;outline:none}.scroll:focus-visible{border-color:var(--text-secondary)}
svg text{fill:var(--text-secondary);font-size:10px}
.dot{cursor:pointer}.dot .hl{opacity:0;transition:opacity .1s}.dot:hover .hl{opacity:.55}.dot.sel .hl{opacity:1}
.tip{position:fixed;pointer-events:none;background:var(--surface-2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:12px;width:max-content;max-width:420px;box-shadow:0 6px 20px rgba(0,0,0,.18);display:none;z-index:9}
.tip .h{display:flex;gap:8px;align-items:baseline;font-weight:600;margin-bottom:4px}.tip .h .m{font-weight:400;color:var(--text-secondary)}
.tip .kv{color:var(--text-secondary);margin-bottom:4px;font-variant-numeric:tabular-nums}.tip .kv b{color:var(--text-primary);font-weight:600}
.tool{display:grid;grid-template-columns:10px auto 1fr auto;gap:0 6px;align-items:baseline;font-size:12px;line-height:1.5}.tool .sw{width:8px;height:8px;border-radius:50%;align-self:center}.tool .nm{font-weight:600}.tool .lb{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);min-width:0}.tool .st{color:var(--text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap}.tool.err .nm{color:var(--red)}
.tip .say,.panel .say{margin-top:5px;color:var(--text-secondary);font-style:italic;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.tip .flag{margin-top:5px;color:var(--amber);font-weight:600}.tip .hint{margin-top:6px;color:var(--text-secondary);font-size:11px}
.panel{margin-top:10px;border:1px solid var(--line);background:var(--surface-2);border-radius:8px;padding:12px 14px;font-size:13px}
.panel.empty{color:var(--text-secondary);font-size:12.5px;padding:9px 14px}
.panel .top{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.panel .top b{font-size:15px}.panel .top .m{color:var(--text-secondary);font-variant-numeric:tabular-nums}
.panel .nav{margin-left:auto;display:flex;gap:6px}.btn{border:1px solid var(--line);background:var(--surface-1);color:var(--text-primary);border-radius:6px;padding:3px 9px;font:inherit;font-size:12px;cursor:pointer}.btn:hover{background:var(--surface-3)}
.panel .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:6px 14px;margin:10px 0;font-variant-numeric:tabular-nums}.panel .grid div{font-size:12px;color:var(--text-secondary)}.panel .grid b{display:block;font-size:14px;color:var(--text-primary);font-weight:600}
.panel .tools{display:flex;flex-direction:column;gap:6px}.panel .tool{font-size:12.5px}.panel .tool .lb{white-space:normal;overflow-wrap:anywhere}.panel .res{grid-column:2/-1;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11.5px;color:var(--text-secondary);overflow-wrap:anywhere}.panel .tool.err .res{color:var(--red)}
.panel .ctx{margin-top:10px;font-size:12px;color:var(--text-secondary)}.panel .ctx a{color:var(--amber);cursor:pointer;font-weight:600}
.ins{display:grid;grid-template-columns:30px 1fr;gap:2px 12px;padding:12px 14px;border:1px solid var(--line);background:var(--surface-2);border-radius:8px;margin-bottom:10px}
.ins .n{width:22px;height:22px;border-radius:50%;background:var(--amber);color:#1a1a19;font-size:12px;font-weight:600;display:flex;align-items:center;justify-content:center;margin-top:2px}.ins b{font-size:15px;font-weight:600}
.ins .w{color:var(--text-secondary);font-size:12.5px;margin-top:2px;overflow-wrap:anywhere}
.ins .c{font-size:11.5px;color:var(--text-secondary);margin-top:6px;font-variant-numeric:tabular-nums}.ins .c a{color:var(--amber);cursor:pointer;font-weight:600;margin-left:6px}
.pr{margin-top:10px;border:1px solid var(--line);border-radius:6px;background:var(--surface-1);overflow:hidden}
.pr .ph{display:flex;align-items:center;justify-content:space-between;padding:4px 6px 4px 10px;border-bottom:1px solid var(--line);font-size:11.5px;color:var(--text-secondary);font-weight:600}
.pr pre{margin:0;padding:10px 12px;white-space:pre-wrap;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px;line-height:1.5;color:var(--text-primary)}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--grid);vertical-align:top}th{color:var(--text-secondary);font-weight:600}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
details summary{cursor:pointer;color:var(--text-secondary)}

/* Graph-first engineering report. */
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;font-size:13px;line-height:1.45}main{max-width:1440px;padding:18px 24px 32px}header{display:flex;justify-content:space-between;gap:16px;align-items:center;margin-bottom:12px}.wordmark{font-size:14px;font-weight:650;letter-spacing:0}h1{font:600 16px/1.4 system-ui;margin:0}h2{font-size:12px;letter-spacing:0;text-transform:none;margin:16px 0 8px}h2 .sub{font-weight:400;margin-left:8px}h3{font-size:14px;margin:0}p{margin:6px 0}#verdict{display:flex;align-items:center;flex-wrap:wrap;gap:6px 16px;padding:10px 12px;background:var(--surface-2);border:1px solid var(--line);border-radius:6px}#status{display:none}#guidance{font-size:12px;color:var(--text-secondary);margin:0;flex:1;min-width:220px}.tiles{display:flex;flex-wrap:wrap;gap:18px;margin:0;width:100%;border-top:1px solid var(--line);padding-top:8px}.tile{padding:0;background:none;display:flex;align-items:baseline;gap:5px}.tile .v{font:600 13px ui-monospace,monospace}.tile .l{font-size:11px}.scope{font-size:11px;color:var(--text-secondary);margin:12px 0}.action{display:grid;grid-template-columns:22px minmax(0,1fr);gap:8px;padding:12px 0;border-top:1px solid var(--line)}.action-number{font:12px ui-monospace,monospace;color:var(--text-secondary)}.action p{color:var(--text-secondary);margin:4px 0 8px}.action details{margin-top:6px}.action summary{font-size:12px}.action-buttons{display:flex;gap:8px;align-items:center;margin:8px 0}.disclosure{border-top:1px solid var(--line);padding:10px 0}.disclosure>summary{font-size:12px}.observation{padding:10px 0}.evidence p{font-size:12px;overflow-wrap:anywhere}.pr pre{font-size:12px;overflow-wrap:anywhere}.btn{padding:5px 9px;min-height:28px}button:focus-visible,summary:focus-visible{outline:2px solid var(--amber);outline-offset:3px}footer{font-size:11px;color:var(--text-secondary);margin-top:14px}.table-scroll{overflow:auto}.tip{max-width:calc(100vw - 24px)}[hidden]{display:none!important}.panel.empty{display:none}.session-context p{overflow-wrap:anywhere}.last-update{border-left:2px solid var(--line);padding-left:10px;margin-top:12px}.eyebrow{font-size:11px;color:var(--text-secondary)}#diagnostics>p{font-size:11px}.legend{gap:5px 12px;font-size:11px}
.explorer{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:10px;margin-top:10px}
#steps,.explorer .panel{height:560px;overflow-y:auto;border:1px solid var(--line);border-radius:6px;margin:0}
#steps{position:relative;outline:none}#steps:focus-visible{border-color:var(--text-secondary)}
.grp>summary{position:sticky;top:0;z-index:1;list-style:none;display:grid;grid-template-columns:22px minmax(0,1fr);gap:0 6px;padding:8px 10px;background:var(--surface-2);border-bottom:1px solid var(--line);color:var(--text-primary)}
.grp>summary::-webkit-details-marker{display:none}
.grp .pn{font:600 12px ui-monospace,monospace;color:var(--text-secondary)}
.grp .pt{font-weight:600;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow-wrap:anywhere}
.grp.sys .pt{font-weight:400;color:var(--text-secondary)}
.grp .pm{grid-column:2;font-size:11px;color:var(--text-secondary);font-variant-numeric:tabular-nums}
.step{display:grid;grid-template-columns:30px 10px minmax(0,1fr) auto;gap:0 6px;align-items:baseline;padding:5px 10px;cursor:pointer;border-bottom:1px solid var(--grid);font-size:12.5px}
.step:hover{background:var(--surface-2)}.step.sel{background:color-mix(in srgb,var(--text-primary) 10%,transparent);box-shadow:inset 3px 0 0 var(--text-primary)}
.step .ix{font:11px ui-monospace,monospace;color:var(--text-secondary);text-align:right}.step.flag .ix{color:var(--amber);font-weight:700}
.step .sw{width:8px;height:8px;border-radius:50%;align-self:center}
.step .ds{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.step .ds b{font-weight:600}.step .ds span{color:var(--text-secondary)}.step.err .ds b{color:var(--red)}
.step .st{font-size:11px;color:var(--text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap}
.explorer .panel .say{-webkit-line-clamp:8}.explorer .panel .ctx{overflow-wrap:anywhere}.band{cursor:pointer}
html.embedded body{background:none}html.embedded main{padding:0}
@media(max-width:640px){.explorer{grid-template-columns:1fr}#steps{height:300px}.explorer .panel{height:auto;max-height:420px}}
@media(max-width:600px){main{padding:12px}#verdict{gap:6px}#guidance{min-width:0;flex-basis:100%}.tiles{gap:10px 16px}.panel .tool{grid-template-columns:10px minmax(0,1fr)}.panel .tool .lb,.panel .tool .st{grid-column:2}.panel .nav{margin-left:0}}
@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}
</style></head><body><main>
<header><span class="wordmark">▧ CHECKERED FLAG</span><span id="subtitle" class="sub"></span></header>
<section id="verdict" aria-labelledby="title"><div id="status" class="eyebrow"></div><h1 id="title"></h1><p id="guidance"></p><div id="tiles" class="tiles"></div></section>
<section id="followups"><h2>Suggested follow-ups <span class="sub">Review before applying</span></h2><div id="insights"></div></section>
<section id="diagnostics"><h2>Session steps <span class="sub">Grouped by your requests · ↑ ↓ to move</span></h2>
<div class="scroll" id="strip"><svg id="orbit"></svg></div>
<div class="legend" id="legend"></div>
<div class="explorer"><div id="steps" tabindex="0" aria-label="Session steps. Use up and down arrows to move."></div><div class="panel empty" id="panel"></div></div>
</section>
<p class="scope">This reviews workflow signals. It does not verify task completion or prove that an error is still unresolved.</p>
<details id="observations" class="disclosure"><summary id="observation-title">Other observations</summary><p class="sub">These events can be normal. They do not, by themselves, call for a workflow change.</p><div id="observation-list"></div></details>
<details class="session-context disclosure"><summary>Request &amp; last agent update</summary><p id="session-task"></p><p id="session-facts" class="sub"></p><div id="last-update" class="last-update"></div></details>
<details class="disclosure"><summary>Cost breakdown</summary><div class="sub" id="costline" style="margin:12px 0"></div><div class="sub" id="mix" style="margin-top:22px"></div>
</details>
<footer>Local transcript review · <span id="session-id"></span></footer>
</main>
<div class="tip" id="tip"></div>
<script>
const D=__DATA__, S=D.summary, m=D.meta, rows=D.rows;
if(self!==top)document.documentElement.classList.add('embedded');
const dark=matchMedia('(prefers-color-scheme: dark)').matches;
const col=Object.fromEntries(D.categories.map(c=>[c.key,dark?c.dark:c.light])); const RED=dark?D.red.dark:D.red.light;
const catLabel=Object.fromEntries(D.categories.map(c=>[c.key,c.label]));
const usd=n=>n==null?'–':n>=100?'$'+n.toFixed(0):n>=0.005?'$'+n.toFixed(2):n>0?'<$0.01':'$0';
const k=n=>n>=1e6?(n/1e6).toFixed(1)+'M':n>=10000?(n/1000).toFixed(0)+'k':n>=1000?(n/1000).toFixed(1)+'k':String(n);
const dur=s=>s==null?'–':s<10?s.toFixed(1)+'s':s<60?s.toFixed(0)+'s':s<3600?Math.floor(s/60)+'m '+String(Math.round(s%60)).padStart(2,'0')+'s':(s/3600).toFixed(1)+'h';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const t=s=>s?new Date(s*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'}):'';
const mark=new Map(); D.brief.actions.forEach(i=>i.idxs.forEach(ix=>{ if(!mark.has(ix)) mark.set(ix,i); }));
const toolCat=n=>n.startsWith('mcp__')?'mcp':({Read:'read',Grep:'read',Glob:'read',LS:'read',ToolSearch:'read',Bash:'shell',BashOutput:'shell',KillShell:'shell',Monitor:'shell',Edit:'edit',Write:'edit',MultiEdit:'edit',NotebookEdit:'edit',Agent:'agent',Task:'agent',Skill:'agent',SendMessage:'agent',Workflow:'agent',WebFetch:'web',WebSearch:'web'})[n]||'other';
const shortName=n=>n.startsWith('mcp__')?n.split('__').slice(1).join(' › '):n;

// Harness events are recorded as prompts; label them so they do not read as user requests.
const promptLabel=p=>{const s=p.text.trim();if(!s.startsWith('<'))return {text:s,sys:false};let mm;
 if(s.startsWith('<task-notification')){mm=s.match(/<summary>([\s\S]*?)(<\/summary>|$)/);return {text:'Background task finished'+(mm?': '+mm[1].trim():''),sys:true};}
 if(mm=s.match(/<command-name>\/?([^<]+)<\/command-name>/))return {text:'Command /'+mm[1].trim(),sys:true};
 return {text:'System event',sys:true};};
const B=D.brief;
document.getElementById('title').textContent=B.title;
document.getElementById('guidance').textContent=B.guidance;
document.getElementById('verdict').classList.add(B.state);
document.getElementById('status').textContent={review:'Worth reviewing',clear:'No action indicated',unknown:'Assessment unavailable'}[B.state];
document.getElementById('subtitle').textContent=m.first_ts?new Date(m.first_ts*1000).toLocaleDateString([],{month:'short',day:'numeric',year:'numeric'}):'Session review';
document.getElementById('session-id').textContent=m.session.slice(0,8);
const task=D.prompts.find(p=>p.text&&!p.text.trim().startsWith('<'));
document.getElementById('session-task').textContent=task?task.text.replace(/\s+/g,' ').slice(0,240)+(task.text.length>240?'…':''):'No readable user request recorded.';
const lastUpdate=[...rows].reverse().find(r=>r.text&&!r.tools.length);
document.getElementById('last-update').innerHTML=lastUpdate?`<span class="eyebrow">Last agent update · excerpt</span><p>${esc(lastUpdate.text)}${lastUpdate.text_chars>lastUpdate.text.length?'…':''}</p>`:'';
const activities=Object.entries(rows.reduce((a,r)=>{a[r.cat]=(a[r.cat]||0)+1;return a;},{})).sort((a,b)=>b[1]-a[1]).slice(0,3).map(([c,n])=>`${catLabel[c]||c} (${n})`).join(' · ');
document.getElementById('session-facts').textContent=`${S.prompts} user request${S.prompts===1?'':'s'} · ${S.tool_errors} tool error${S.tool_errors===1?'':'s'} recorded${activities?' · '+activities:''}`;
document.getElementById('tiles').innerHTML=[['Elapsed',dur(S.duration)],['API calls',S.api_calls],['Peak context',k(S.peak_context)],['Tool errors',S.tool_errors],['Estimated cost',usd(S.cost_total)+(S.unpriced.length?'+':'')]].map(([l,v])=>`<div class="tile"><div class="v">${v}</div><div class="l">${l}</div></div>`).join('');
document.getElementById('followups').hidden=!B.actions.length;
const CP=S.cost_parts;
document.getElementById('costline').innerHTML=(S.by_model.length?'By model: '+S.by_model.map(b=>`<span class="mono">${esc(b.model)}</span> ${usd(b.cost)} (${b.calls} calls)`).join(' · ')+'<br>':'')
 +`By type: output ${usd(CP.output)} · cache reads ${usd(CP.cache_read)} · cache writes ${usd(CP.cache_write)} · uncached input ${usd(CP.input)} · estimate at API list prices, not an invoice`
 +(S.unpriced.length?`<br>Not priced (no rate on file): ${S.unpriced.map(u=>esc(u.model)+' '+u.calls+' calls').join(', ')}`:'')
 +(D.self_run?`<br>Excludes this checkered-flag run (${D.self_run.calls} calls, ${usd(D.self_run.cost)}).`:'');

// dot size = wall time of the call, capped at the 95th percentile so one long build doesn't flatten everything else
const n=rows.length, secsSorted=rows.map(r=>r.secs||0).sort((a,b)=>a-b);
const CAP=Math.max(5,secsSorted[Math.floor((n-1)*0.95)]||0);
const minR=2,maxR=n>300?4:5,gap=4;
const rad=r=>minR+Math.sqrt(Math.min(r.secs||0,CAP)/CAP)*(maxR-minR);
const sz=s=>`<i style="width:${2*(minR+Math.sqrt(Math.min(s,CAP)/CAP)*(maxR-minR))}px;height:${2*(minR+Math.sqrt(Math.min(s,CAP)/CAP)*(maxR-minR))}px"></i>`;
document.getElementById('legend').innerHTML=D.categories.map(c=>`<span><i style="background:${col[c.key]}"></i>${c.label}</span>`).join('')
 +`<span><i class="err"></i>tool error</span><span><i class="ring"></i>review item</span><span class="sep"></span>`
 +`<span>${sz(0)} instant</span><span>${sz(CAP/4)} ${dur(CAP/4)}</span><span>${sz(CAP)} ${dur(CAP)}+</span>`;

const tip=document.getElementById('tip');
function showTip(e,h){tip.innerHTML=h;tip.style.display='block';const w=tip.offsetWidth,hh=tip.offsetHeight;let x=e.clientX+14,y=e.clientY+14;if(x+w>innerWidth-8)x=e.clientX-w-14;if(y+hh>innerHeight-8)y=e.clientY-hh-14;x=Math.max(8,Math.min(x,document.documentElement.clientWidth-w-8));y=Math.max(8,y);tip.style.left=x+'px';tip.style.top=y+'px';}
function hideTip(){tip.style.display='none';}
const toolRow=(tc,full)=>{const st=[tc.dur!=null?dur(tc.dur):'',tc.chars?k(tc.chars)+' chars':''].filter(Boolean).join(' · ');
 return `<div class="tool${tc.error?' err':''}"><span class="sw" style="background:${tc.error?RED:col[toolCat(tc.name)]}"></span><span class="nm">${tc.error?'✗ ':''}${esc(shortName(tc.name))}</span><span class="lb">${esc(tc.label)}</span><span class="st">${st}</span>${full&&tc.snippet?`<div class="res">${tc.error?'error: ':'→ '}${esc(tc.snippet)}</div>`:''}</div>`;};
function callTip(r){return `<div class="h">Call ${r.idx} · ${esc(catLabel[r.cat]||r.cat)}</div><div class="kv">${dur(r.secs)} · ${usd(r.cost)} · ${k(r.context)} context</div><div>${r.errors?'Tool error recorded':r.tools.length+' tool calls'}</div><div class="hint">Click to inspect</div>`;}
const NS='http://www.w3.org/2000/svg'; const el=(nm,a,p)=>{const e=document.createElementNS(NS,nm);for(const [x,v] of Object.entries(a))e.setAttribute(x,v);if(p)p.appendChild(e);return e;};

// pinned details panel + keyboard navigation

const panel=document.getElementById('panel'),strip=document.getElementById('strip'),stepsEl=document.getElementById('steps');let sel=null;
function select(ix,scroll=true){if(ix==null||!n)return;
 ix=Math.max(0,Math.min(n-1,ix));sel=ix;const r=rows[ix],i=mark.get(ix),p=D.prompts[r.prompt_idx];
 document.querySelectorAll('.dot.sel,.step.sel').forEach(d=>d.classList.remove('sel'));const g=document.getElementById('c'+ix);if(g)g.classList.add('sel');
 const row=document.getElementById('s'+ix);if(row){row.parentElement.open=true;row.classList.add('sel');
  if(scroll){const a=row.offsetTop,b=a+row.offsetHeight,head=row.parentElement.firstElementChild.offsetHeight;if(a<stepsEl.scrollTop+head)stepsEl.scrollTop=a-head;else if(b>stepsEl.scrollTop+stepsEl.clientHeight)stepsEl.scrollTop=b-stepsEl.clientHeight+8;}}
 panel.className='panel';
 panel.innerHTML=`<div class="top"><b>Step #${ix}</b><span class="m">${t(r.ts)} · ${esc(r.model||'')} · ${catLabel[r.cat]||''}</span><span class="nav"><button class="btn" data-go="-1">↑ prev</button><button class="btn" data-go="1">↓ next</button></span></div>`
  +`<div class="grid"><div>Ran<b>${dur(r.secs)}</b></div><div>Cost<b>${usd(r.cost)}</b></div><div>Context<b>${k(r.context)}</b></div><div>Change<b>${r.delta>=0?'+':''}${k(r.delta)}</b></div><div>Output<b>${k(r.output)}</b></div><div>Cache read / write<b>${k(r.cache_read)} / ${k(r.cache_create)}</b></div></div>`
  +(r.tools.length?`<div class="tools">${r.tools.map(tc=>toolRow(tc,true)).join('')}</div>`:'<div class="sub">Text only, no tools.</div>')
  +(r.text?`<div class="say">“${esc(r.text)}”</div>`:'')
  +`<div class="ctx">${p?`Request ${r.prompt_idx+1}: ${esc(promptLabel(p).text.slice(0,180))}`:''}${i?`<br><a data-card="${i.n}">⚑ Part of follow-up ${i.n}: ${esc(i.title)}</a>`:''}</div>`;
 panel.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>select(sel+ +b.dataset.go));
 panel.querySelectorAll('[data-card]').forEach(a=>a.onclick=()=>revealCard(a.dataset.card));}
// Arrow keys only act inside the explorer, so the page still scrolls normally elsewhere.
document.getElementById('diagnostics').addEventListener('keydown',e=>{if(sel==null)return;const d={ArrowDown:1,ArrowRight:1,ArrowUp:-1,ArrowLeft:-1}[e.key];if(d){select(sel+d);e.preventDefault();}});
(function(){if(!n)return;const groups=[];rows.forEach(r=>{const g=groups[groups.length-1];if(g&&g.pi===r.prompt_idx)g.rows.push(r);else groups.push({pi:r.prompt_idx,rows:[r]});});
 const desc=r=>{if(!r.tools.length)return `<b>Reply</b> <span>${esc((r.text||'').slice(0,140))}</span>`;const tc=r.tools.find(x=>x.error)||r.tools[0];return `<b>${tc.error?'✗ ':''}${esc(shortName(tc.name))}</b> <span>${esc(tc.label)}</span>${r.tools.length>1?` <span>+${r.tools.length-1}</span>`:''}`;};
 const stepRow=r=>`<div class="step${r.errors?' err':''}${mark.has(r.idx)?' flag':''}" id="s${r.idx}" data-ix="${r.idx}"><span class="ix">${mark.has(r.idx)?'⚑':''}${r.idx}</span><span class="sw" style="background:${r.errors?RED:col[r.cat]}"></span><span class="ds">${desc(r)}</span><span class="st">${dur(r.secs)} · ${k(r.context)}</span></div>`;
 stepsEl.innerHTML=groups.map(g=>{const p=D.prompts[g.pi],L=p?promptLabel(p):{text:'Before the first request',sys:true};const secs=g.rows.reduce((a,r)=>a+(r.secs||0),0),cost=g.rows.reduce((a,r)=>a+(r.cost||0),0);
  return `<details class="grp${L.sys?' sys':''}" open><summary><span class="pn">${g.pi+1}</span><span class="pt">${esc(L.text)}</span><span class="pm">${p?t(p.ts)+' · ':''}${g.rows.length} step${g.rows.length===1?'':'s'} · ${dur(secs)} · ${usd(cost)}</span></summary>${g.rows.map(stepRow).join('')}</details>`;}).join('');
 stepsEl.addEventListener('click',e=>{const row=e.target.closest('.step');if(row)select(+row.dataset.ix,false);});})();

(function(){const svg=document.getElementById('orbit');if(!n)return;
 const maxCtx=Math.max(...rows.map(r=>r.context),1);const AMB=getComputedStyle(document.documentElement).getPropertyValue('--amber').trim();
 const padL=36,padR=12,plotH=64,top=24,H=top+plotH+maxR+20;
 // overview strip: always fits the width, so dots shrink and may overlap in long sessions
 const xs=[];let cx=padL;rows.forEach(r=>{const rr=rad(r);cx+=rr;xs.push(cx);cx+=rr+gap;});const W=Math.max(320,strip.clientWidth||900),scale=(W-padL-padR)/(cx-padL);for(let j=0;j<xs.length;j++)xs[j]=padL+(xs[j]-padL)*scale;cx=W-padR;const rs=Math.min(1,Math.max(0.4,scale)),R=r=>rad(r)*rs;
 const x=i=>xs[Math.max(0,Math.min(n-1,i))],y=c=>top+plotH-(c/maxCtx)*plotH,edge=i=>x(i)-R(rows[Math.max(0,Math.min(n-1,i))])-gap*rs/2;
 svg.setAttribute('width','100%');svg.setAttribute('height',H);svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
 D.prompts.forEach((p,i)=>{if(p.call_idx>=n)return;const nx=D.prompts[i+1];const x0=edge(p.call_idx),x1=nx&&nx.call_idx<n?edge(nx.call_idx):cx;if(x1<=x0)return;const g=el('g',{class:'band'},svg);
  el('rect',{x:x0,y:4,width:x1-x0,height:H-8,rx:4,fill:'currentColor',opacity:i%2?0.06:0.025,style:'color:var(--text-primary)'},g);
  if(x1-x0>14){const tx=el('text',{x:x0+4,y:H-7},g);tx.textContent=i+1;}
  g.addEventListener('mousemove',e=>showTip(e,`<div class="h">Prompt ${i+1}<span class="m">${t(p.ts)} · ${usd(p.cost)}</span></div><div>${esc(promptLabel(p).text)}</div>`));g.addEventListener('mouseleave',hideTip);g.addEventListener('click',()=>select(p.call_idx));});
 [0.5,1].forEach(f=>{el('line',{x1:padL,x2:cx,y1:y(maxCtx*f),y2:y(maxCtx*f),stroke:'var(--grid)','stroke-dasharray':'2 4'},svg);const tx=el('text',{x:4,y:y(maxCtx*f)+3},svg);tx.textContent=k(maxCtx*f);});
 el('line',{x1:padL,x2:cx,y1:y(0)+maxR+2,y2:y(0)+maxR+2,stroke:'var(--grid)'},svg);
 // faint line through the dots so the growth reads at a glance even when dots are small
 el('polyline',{points:rows.map(r=>`${x(r.idx)},${y(r.context)}`).join(' '),fill:'none',stroke:'var(--text-secondary)','stroke-width':0.75,opacity:0.35},svg);
 D.markers.forEach(mk=>{const i=Math.min(n-1,mk.call_idx);const xx=edge(i),isC=mk.kind==='compact';const g=el('g',{},svg);
  el('line',{x1:xx,x2:xx,y1:top-8,y2:H-12,stroke:'var(--text-secondary)','stroke-dasharray':'4 3','stroke-width':1.5},g);
  const tx=el('text',{x:xx+4,y:top},g);tx.textContent=isC?'compacted':'api error';
  g.addEventListener('mousemove',e=>showTip(e,isC?`<div class="h">Compaction<span class="m">${t(mk.ts)} · ${esc(mk.trigger)}</span></div><div>${k(mk.pre_tokens)} tokens summarised</div>`:`<div class="h">API error<span class="m">${t(mk.ts)}</span></div><div>${esc(mk.text)}</div>`));g.addEventListener('mouseleave',hideTip);});
 rows.forEach(r=>{const g=el('g',{id:'c'+r.idx,class:'dot'},svg),rr=R(r),cy=y(r.context),i=mark.get(r.idx),X=x(r.idx);
  el('rect',{x:X-rr-gap/2,y:top-8,width:rr*2+gap,height:H-top-12,fill:'transparent'},g);
  el('circle',{class:'hl',cx:X,cy,r:rr+3.5,fill:'none',stroke:'var(--text-primary)','stroke-width':1.5},g);
  if(i)el('circle',{cx:X,cy,r:rr+1.8,fill:'none',stroke:AMB,'stroke-width':1.2},g);
  el('circle',{cx:X,cy,r:rr,fill:col[r.cat],opacity:0.92},g);
  if(r.errors)el('circle',{cx:X,cy,r:Math.max(1.5,rr*0.45),fill:RED},g);
  g.addEventListener('mousemove',e=>showTip(e,callTip(r)));g.addEventListener('mouseleave',hideTip);g.addEventListener('click',e=>{e.stopPropagation();hideTip();select(r.idx);stepsEl.focus({preventScroll:true});});});
 D.brief.actions.forEach(i=>{const xs0=x(i.start),xe=x(i.end);const g=el('g',{style:'cursor:pointer'},svg);
  if(xe-xs0>4)el('line',{x1:xs0,x2:xe,y1:14,y2:14,stroke:AMB,'stroke-width':1.5,opacity:0.7},g);
  el('circle',{cx:xs0,cy:14,r:7,fill:AMB},g);const tx=el('text',{x:xs0,y:17.5,'text-anchor':'middle',style:'fill:#1a1a19;font-weight:600'},g);tx.textContent=i.n;
  g.addEventListener('mousemove',e=>showTip(e,`<div class="h">⚑ ${i.n}<span class="m">calls #${i.start}${i.end!==i.start?'–'+i.end:''}</span></div><div>${esc(i.title)}</div><div class="hint">Click to open the prompt card</div>`));g.addEventListener('mouseleave',hideTip);
  g.addEventListener('click',()=>revealCard(i.n));});
})();

function evidence(i){return `<details class="evidence"><summary>Why this was flagged</summary><p>${esc(i.title)}</p><p class="sub">${esc(i.where)}</p><p class="sub">Calls #${i.start}–${i.end}${i.dollars>=0.005?' · '+usd(i.dollars)+' associated cost (not estimated savings)':''}</p><button class="btn" data-show="${i.start}">Show steps →</button></details>`;}
document.getElementById('insights').innerHTML=B.actions.map((i,index)=>`<article class="action" id="ins${i.n}"><div class="action-number">${String(index+1).padStart(2,'0')}</div><div><h3>${esc(i.heading)}</h3><p>${esc(i.guidance)}</p><div class="action-buttons"><button class="btn" data-copy="${i.n}" aria-live="polite">Copy follow-up prompt</button><button class="btn" data-show="${i.start}">Show steps #${i.start}–${i.end}</button></div><details class="prompt"><summary>Read prompt</summary><div class="pr"><div class="ph"><span>${esc(i.paste)}</span></div><pre id="pr${i.n}">${esc(i.prompt)}</pre></div></details>${evidence(i)}</div></article>`).join('');
document.getElementById('observations').hidden=!B.observations.length;
document.getElementById('observation-title').textContent=`Other observations · ${B.observations.length}`;
const observationNames={churn:'Extended exploration',spike:'Context grew sharply',cache:'Prompt cache refreshed',compact:'Context was compacted',budget:'Output concentrated in one request'};
document.getElementById('observation-list').innerHTML=B.observations.map(i=>`<div class="observation" id="ins${i.n}"><h3>${esc(observationNames[i.kind]||i.title)}</h3>${evidence(i)}</div>`).join('');
function revealCard(id){const card=document.getElementById('ins'+id);if(!card)return;let p=card.parentElement;while(p){if(p.tagName==='DETAILS')p.open=true;p=p.parentElement;}card.scrollIntoView({behavior:'smooth',block:'center'});}
async function copyPrompt(b){const txt=document.getElementById('pr'+b.dataset.copy).textContent;try{if(navigator.clipboard&&isSecureContext){await navigator.clipboard.writeText(txt);}else{const ta=document.createElement('textarea');ta.value=txt;document.body.appendChild(ta);ta.select();const ok=document.execCommand('copy');ta.remove();if(!ok)throw Error('Clipboard unavailable');}b.textContent='Copied';}catch{b.textContent='Select text to copy';}setTimeout(()=>b.textContent='Copy follow-up prompt',2200);}
document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=()=>copyPrompt(b));
document.querySelectorAll('[data-show]').forEach(a=>a.onclick=()=>{select(+a.dataset.show);document.getElementById('diagnostics').scrollIntoView({behavior:'smooth',block:'start'});});
document.getElementById('mix').innerHTML=`Tools: ${S.tool_mix.map(([nm,c])=>`<span class="mono">${esc(nm)}</span> ${c}`).join(' · ')}${S.subagents?` · ${S.subagents} subagent${S.subagents>1?'s':''} (${k(D.subagents.reduce((a,s)=>a+s.output,0))} output tokens, not in this context)`:''} · ${S.prompts} prompts`;
if(n)select(B.actions.length?B.actions[0].start:0);else document.getElementById('diagnostics').hidden=true;
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="session id, or path to a .jsonl transcript (default: $CLAUDE_CODE_SESSION_ID, else newest for --project)")
    ap.add_argument("--project", help="project cwd whose transcript dir to use (default: current dir)")
    ap.add_argument("--out", help="output .html path (default: ~/.claude/checkered-flag/<session>.html)")
    ap.add_argument("--open", action="store_true", help="open the result in the default browser")
    ap.add_argument("--json", action="store_true", help="also write <out>.json with the parsed data")
    ap.add_argument("--churn", type=int, default=6, help="consecutive no-progress calls that count as a stuck episode (default 6)")
    ap.add_argument("--spike", type=int, default=30000, help="context jump in tokens worth reporting (default 30000)")
    ap.add_argument("--max-episodes", type=int, default=4, help="stuck episodes to report (default 4)")
    ap.add_argument("--include-self", action="store_true", help="keep the checkered-flag run itself in the map (default: excluded)")
    ap.add_argument("--max-spikes", type=int, default=2, help="context spikes to report (default 2)")
    args = ap.parse_args()

    path = resolve_transcript(args)
    data = analyze(path, args)
    insights = build_insights(data, args)
    summary = summarize(data, insights)
    out = Path(args.out) if args.out else DEFAULT_OUT_DIR / f"{path.stem}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(data, summary, insights), encoding="utf-8")
    if args.json:
        out.with_suffix(".json").write_text(json.dumps({"summary": summary, "insights": insights, **data}, indent=1, default=str), encoding="utf-8")
    print_summary(data, summary, insights, out)
    if args.open:
        # html_render caps inline pages at 512 KB; larger reports fall back to the browser.
        if os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "t3-code" and out.stat().st_size < 480_000:
            print(f"T3 inline: {out}")
        else:
            webbrowser.open(out.as_uri())
            print("The report has opened in the browser.")


if __name__ == "__main__":
    main()
