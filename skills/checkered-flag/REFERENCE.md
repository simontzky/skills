# checkered-flag reference

Not loaded by the skill; read it when changing or debugging the script.

Generate the map with the bundled script (Python 3, no dependencies):

```bash
python3 ~/.claude/skills/checkered-flag/session_map.py            # current session ($CLAUDE_CODE_SESSION_ID), newest transcript for cwd as fallback
python3 ~/.claude/skills/checkered-flag/session_map.py --session <id-or-.jsonl-path>
python3 ~/.claude/skills/checkered-flag/session_map.py --project "/path/to/project"   # newest session of another project
python3 ~/.claude/skills/checkered-flag/session_map.py --open     # also open in the default browser
python3 ~/.claude/skills/checkered-flag/session_map.py --json     # also dump parsed data next to the HTML
```

It reads `~/.claude/projects/<project-slug>/<session>.jsonl` (plus `<session>/subagents/*.jsonl`), writes a
self-contained HTML page to `~/.claude/checkered-flag/<session>.html`, and prints a concise attention digest as text.
Tuning flags: `--churn 6` (no-progress calls that make an episode), `--spike 30000`, `--max-spikes 2`, `--include-self` (keep the checkered-flag run itself in the map).

## Old manual steps (superseded by the forked skill)

1. Run the script. If the user named another session or project, pass it; otherwise take the current session.
   The transcript is written as the session runs, so a map of the current session covers everything up to the
   moment the script ran.
2. Show it. If an inline HTML render tool is available (e.g. `html_render`) and the file is under ~450 KB, read
   the HTML and render it; otherwise use `--open` or give the path. Big sessions (1000+ calls) exceed inline
   limits, so use `--open`.
3. Relay the total cost and the per-model split in one or two sentences, then the prompt cards in the script's order
   (review priority, then associated cost). Add what the page cannot know: why the loop happened in this session and whether the fix applies.
   Do not list raw stats; the tiles already do.

## Report hierarchy and attention policy

The first screen is a compact engineering report: a small attention strip, inline session metrics,
follow-up rows and the step explorer. Follow-up rows sit directly below the verdict, with
copy and inspect buttons visible without expanding anything. Request text and the last agent update
are collapsed, as are cost breakdowns. Use system typography, neutral surfaces,
and compact spacing; keep the step list as the primary navigation surface.

`review_brief()` is shared by the HTML and terminal digest. It promotes only detected sustained error,
polling, and identical-call episodes to follow-ups (at most three; errors first, then associated cost).
These are **worth reviewing**, not confirmed unresolved blockers. Episode detection uses `--churn`
consecutive low-text calls (default six); shorter problems can be missed. Do not claim task completion,
correctness, or that a session is error-free from this report. No candidate means **no workflow follow-up indicated**.

Reading stretches, context spikes, cache refreshes, compactions and concentrated output appear under
collapsed **Other observations**. They can be normal; they no longer automatically prescribe new standing rules.
Each primary follow-up has concise guidance, an expandable copyable prompt, and separate expandable evidence.
Costs attached to evidence are associated spending, not demonstrated waste or potential savings.
The digest prints only the verdict, three metrics, scope, and primary copyable prompts.

**Session steps** is the main navigation: a scrolling list of calls grouped under the user's requests (harness
events such as task notifications and slash commands get muted group headers), with the selected step's details in
a panel beside it (below it under 640px). Both have fixed pixel heights so the page works inside T3's inline frame,
which rejects `vh`. Up/down arrows move the selection while focus is in that section. The context chart above the
list is an overview that always fits the width; clicking a dot or a request band selects the matching step.
Only primary review items get amber markers. **Cost breakdown** is collapsed.

With `--open` inside T3 Code (`CLAUDE_CODE_ENTRYPOINT=t3-code`) the script prints `T3 inline: <path>` instead of
opening a browser, and the skill renders that file with `html_render`. Reports over 480 KB still open in the browser.

The page is self-contained, adapts to narrow screens and dark mode, uses native disclosure controls,
and reports clipboard failure without falsely claiming success. Keep the first screen free of raw logs.

## Cost

- Priced per API call from the transcript's usage block, using that call's own model, so mixed-model sessions and
  mid-session `/model` switches are handled. Subagent transcripts are priced by their own models and added in.
- Cache reads and writes are priced separately: reads at the model's cache-read rate (0.025x on Fable 5.1, 0.05x on
  Opus 5.5, 0.1x elsewhere), writes at 1.25x input for 5-minute TTL and 2x for 1-hour TTL, split from the usage
  block. Fast mode doubles Opus 5 / 5.5. Haiku 5.5 uses its higher rate above 100k prompt tokens.
- Rates live in `PRICES` at the top of `session_map.py`, copied from the Claude API rate card (cached 2026-10-06).
  Models without a rate (older or retired ones, Mythos 5) are listed as "not priced" and counted as zero, never
  guessed. Update `PRICES` when the rate card changes; Fable 5's cache-read rate ($1.00) is derived from the
  rate card's statement that Fable 5.1's $0.25 is a quarter of it.
- It is an API list-price estimate, not an invoice: it ignores discounts, subscription plans, batch pricing, and
  compaction summary calls, which the transcript does not record. Say so when relaying the number.

## Excluding itself

When the session was ended with `/checkered-flag`, or the agent called this skill, that run (the command prompt and
every call after it) is cut from the map and the cost, and shown as one line ("Excludes this checkered-flag run").
Only the last invocation is cut. Pass `--include-self` to keep it.

Insights are heuristics. Polling loops are the usual top item in Unity sessions (waiting on recompiles); the
real fix is a blocking wait, not fewer polls.

## How the skill runs

`SKILL.md` is a forked skill (`context: fork`, `model: sonnet`, `effort: low`). Claude Code runs the script as a
`!` shell injection while rendering the skill, with `${CLAUDE_SESSION_ID}` and `$ARGUMENTS` substituted, so the
forked Sonnet subagent starts with a tiny prompt (the digest) and only repeats it back. It never sees the
conversation, so it costs a few cents instead of re-caching a large session under another model. The page is
opened in the browser with `--open`; there is no inline render.

Forked runs of this skill are recognised by the phrase "checkered-flag digest" in the subagent's prompt and left
out of the map and the cost, like the `/checkered-flag` prompt itself. Keep that phrase in `SKILL.md`.
