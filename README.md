<img src="assets/icon.svg" width="64" height="64" alt="">

# skills

Agent skills for Claude Code and other coding agents, installable with [skills.sh](https://skills.sh).

They cover a few things that come up in long agentic sessions: answering at several levels of detail at once, getting a batch of yes/no decisions from the user quickly, and reviewing what a session did and cost afterwards. Each skill is a folder with a `SKILL.md` and, where needed, a small script that uses only the Python 3 standard library. They are written for Claude Code and tested most in [T3 Code](https://t3.codes); where a skill relies on a host feature, the sections below say so and describe the fallback.

## Install

```bash
# pick skills interactively
npx skills add simontzky/skills

# list what is in the repo
npx skills add simontzky/skills --list

# install specific skills globally for Claude Code
npx skills add simontzky/skills -g -a claude-code -s info-layers -s layered-response
```

`layered-response` reads `info-layers`, so install them together.

## Skills

| Skill | Purpose |
|-------|---------|
| `info-layers` | The information-layering model, from L0 title to L4 raw logs. Defines layers, nesting rules, the canonical Markdown form, and how layers map onto chat, PRs, commits and Slack. Consumed by other skills. |
| `layered-response` | Renders an answer as a layered document with the deeper layers in click-to-open sections. Writes a standalone HTML page and opens it in the browser, shows a scrolling inline preview where the host supports HTML, and falls back to Markdown `<details>` or a flat outline. Flags: `--start`, `--max`, `--flat`. |
| `checkered-flag` | Reviews a Claude Code session transcript: attention verdict, cost, call map, and copyable follow-up prompts, as a self-contained HTML report. Python 3 standard library only. Claude Code specific: it reads `~/.claude/projects` transcripts and uses forked-skill frontmatter. |
| `swipe` | Shows pending decisions as swipeable cards: right for yes, left for no, up to write guidance, down for details. Cards form a tree, so an answer unlocks its follow-ups. Cards can carry images. Renders inline in T3 Code or in the browser, and a small local hub hands the answers back to the session that asked, also from a phone when the hub is exposed on a Tailscale tailnet. Python 3 standard library only; macOS, Linux and Windows. |
| `semaphore` | Ends any turn that changed a pull request's readiness with a compact traffic-light block: one linked line per PR with red, yellow and green counts, every red and yellow item, and green items only in the turn they turned green. Plain Markdown, project agnostic. |

### info-layers

A reference model, not a renderer. It defines five layers of the same content (L0 title, L1 abstract, L2 brief, L3 breakdown, L4 raw evidence), the rules that keep them consistent (a tree, shallower layers always complete, deeper layers only support), a canonical Markdown form with nested `<details>`, and how the layers map onto chat, pull requests, commits, Slack, reports and agent handoffs.

- **Requirements:** none. Plain Markdown, works with any agent that loads skills.
- **Usage:** the agent loads it when another skill (such as `layered-response`) or a task asks for content at several zoom levels, e.g. "write the PR description using info-layers".

### layered-response

Answers a prompt as a layered document: title and abstract on top, the brief visible, and breakdown and evidence folded into click-to-open sections. It writes a standalone HTML page to `~/.claude/layered/<date>-<slug>.html` and opens it in the default browser. Where the host can render HTML inline, it also shows a fixed-height scrolling preview in the chat; otherwise it emits Markdown `<details>` (GitHub, Obsidian) or, with `--flat`, a plain heading outline.

- **Requirements:** `info-layers` installed alongside. Inline preview needs a host with an HTML render tool (T3 Code's `html_render`); without one, you get the browser page plus Markdown in chat. The page is opened with `open`, which is the macOS command; on other systems open the linked file yourself.
- **Flags:** `--start L<n>` (deepest layer visible by default, default `L2`), `--max L<n>` (deepest layer produced, default `L4`), `--flat` (headings instead of folds).
- **Usage:**

  ```
  /layered-response --start L1 Should we move rate limiting into the gateway?
  ```

  You get the title and abstract open, one "Brief" fold holding the sections, and per-section folds with the plan and the raw evidence. Toolbar buttons switch the visible depth. See [`skills/layered-response/examples/sample-start-L0.html`](skills/layered-response/examples/sample-start-L0.html) for a full example at `--start L0`.

### checkered-flag

Reviews a Claude Code session from its transcript. It prints a short digest (attention verdict, cost, scope, up to three copyable follow-up prompts for detected error, polling or repeated-call episodes) and writes a self-contained HTML report to `~/.claude/checkered-flag/<session>.html` with a step explorer, context chart and cost breakdown. Cost is an estimate at API list prices, not an invoice.

- **Requirements:** Claude Code only. It reads `~/.claude/projects/<project>/<session>.jsonl` transcripts and runs as a forked skill (`context: fork`, Sonnet, low effort) via a `!` shell injection, so other agents cannot run it as a skill. Python 3 standard library, invoked as `python3`. In T3 Code the report renders inline; elsewhere it opens in the browser.
- **Arguments:** script flags are passed through, e.g. `--session <id-or-path>`, `--project <path>`, `--json`, `--include-self`, `--churn <n>`. The script can also be run directly: `python3 skills/checkered-flag/session_map.py --session <id> --open`. See [`REFERENCE.md`](skills/checkered-flag/REFERENCE.md).
- **Usage:**

  ```
  /checkered-flag
  ```

  At the end of a session. You get the digest in chat and the report in the browser (or inline in T3 Code). The checkered-flag run itself is excluded from the map and the cost.

### swipe

Puts three or more pending yes/no decisions in front of you as a card deck: swipe right for yes, left for no, up to write guidance instead, down for the full details sheet. Cards form a tree, so an answer can unlock follow-up cards. The agent writes the deck as JSON, `swipe.py` serves it on `127.0.0.1` and exits once you send your answers, and the agent acts on them.

- **Requirements:** Python 3 standard library. In T3 Code the deck renders inline in the thread; elsewhere `swipe.py start --open` opens it in the browser. If the page cannot reach `127.0.0.1` (a phone, a remote environment), it shows the answers as text to paste into the chat. Session state is kept in `~/.cache/swipe-skill` (override with `SWIPE_HOME`).
- **Commands:** `swipe.py validate DECK.json`, `start DECK.json [--open]`, `wait SESSION [--timeout SECONDS]`, `status SESSION`, `discard SESSION`.
- **Usage:**

  ```
  /swipe
  ```

  Or let the agent use it when it has several decisions queued. You get a deck, answer it, press **Send to agent**, and the agent reports what it understood and carries out the decisions. See [`skills/swipe/examples/deck.json`](skills/swipe/examples/deck.json) for the deck format.

### semaphore

Shows how close each pull request is to shipping, as the last few lines of a reply. It appears only in turns that changed a PR's readiness (commits pushed, CI finished, a review arrived, a blocker appeared or was cleared), or when you ask with `/semaphore` or "can we ship?".

```markdown
🚦 [#185](https://github.com/org/repo/pull/185) 🔴0 🟡2 🟢5\
🟡 AWS region check: **you** compare with `AMP_QUERY_ENDPOINT` in Vercel\
🟡 First real run: not run against AWS yet\
🟢 Backoff change: CI green
```

- 🔴 must be fixed before merging and names who acts, 🟡 is done but unproven or an accepted risk, 🟢 is done and verified. Nothing is green without evidence.
- Red and yellow items are listed every time; a green item is shown once, in the turn it turned green, and after that only counted.
- **Requirements:** none. Plain Markdown with hard line breaks (`\`), which render in T3 Code and GitHub; Slack ignores them.

## Layout

```
skills/<name>/SKILL.md   # one folder per skill, plus any scripts or assets it needs
```

## Contributing

Issues and pull requests are welcome at [github.com/simontzky/skills](https://github.com/simontzky/skills). For a new skill, add a folder under `skills/` and a row and section in this README.

## License

[MIT](LICENSE) © 2026 Šimon Kautzký

Created in [T3 Code](https://t3.codes).
