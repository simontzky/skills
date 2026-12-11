<img src="assets/icon.svg" width="64" height="64" alt="">

# skills

Agent skills for Claude Code and other agents, installable with [skills.sh](https://skills.sh).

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

## Layout

```
skills/<name>/SKILL.md   # one folder per skill, plus any scripts or assets it needs
```

Created in [T3 Code](https://t3.codes).
