---
name: checkered-flag
description: "Review a Claude Code session with a concise attention verdict, session overview, and copyable follow-up prompts. Keep routine observations and detailed call logs collapsed in the artifact. Use at the end of an agentic session or when asked to map, cost, or review a session. Optional argument: a session id or script flags."
context: fork
agent: general-purpose
model: sonnet
effort: low
background: false
---

Relay this checkered-flag digest to the user exactly as written. Add nothing, run no tools. The session report has opened in the browser.

!`python3 "${CLAUDE_SKILL_DIR}/session_map.py" --open --session ${CLAUDE_SESSION_ID} $ARGUMENTS 2>&1 || true`
