---
name: layered-response
description: Answer a prompt as a layered, expandable document — a brief (L2) visible by default with deeper breakdown (L3) and raw evidence (L4) folded into click-to-open sections, plus a title (L0) and one-paragraph abstract (L1) on top. In T3 Code it renders an interactive HTML page via html_render (template.html in this folder); elsewhere it emits Markdown with <details> or a flat heading outline. Use when the user asks for a "layered" answer, wants to "zoom in" or "drill down", invokes /layered-response, or when readers have mixed depth needs. Accepts `--start L<n>`, `--max L<n>`, `--flat`.
---

# Layered response

Render the answer to the user's prompt using the information-layer model. **Read
`info-layers` first** (`../info-layers/SKILL.md` next to this skill, or wherever it is installed; install both together) — it defines
the layers, the tree rules, and the exact Markdown markup. This skill only decides what is
visible and how it is presented in chat.

## Arguments

Parse these from the invocation text; everything else is the prompt to answer.

| Flag | Default | Meaning |
|------|---------|---------|
| `--start L<n>` | `L2` | Deepest layer shown without opening anything. Layers above it are always shown; layers below it are folded. |
| `--max L<n>` | `L4` | Deepest layer produced at all. Use `--max L3` when there is no evidence to show, `--max L2` for a plain brief. |
| `--flat` | off | Emit headings instead of `<details>` (for destinations that don't render HTML). |

## Procedure

1. **Do the work first.** Research, read code, run commands — whatever the prompt needs.
   Collect raw outputs; they become L4. Don't write anything layered until you know the
   answer.
2. **Write the tree top-down**, L0 → L4, following `info-layers`. Write L0 and L1 last if the
   answer is still moving while you write L2–L3, then re-read all layers once for
   consistency: no conclusion appears below L2 that is missing above it.
3. **Render** per the layout below. Everything at or above `--start` is open; everything
   below is inside `<details>`, nested so each L3 hangs under its own L2 section and each
   L4 under its own L3 item.
4. **Stop at the content.** No preamble ("Here is a layered response…"), no closing offer.

## Rendering

Pick the renderer by destination. **Chat views usually do not render Markdown `<details>`**
(T3 Code's does not), so the default in an interactive session is the HTML page.

### A. Interactive page (default when HTML can be shown)

Inline chat frames have a **fixed height set once at render time**; they do not grow
when a fold opens. So the page is produced in two forms from the same content:

1. **Standalone file (primary).** Copy `template.html`, replace everything between
   `<!-- CONTENT START -->` and `<!-- CONTENT END -->`, and give the page its own
   background and a centered ~760px column (see `examples/sample-start-L0.html` in this skill folder, which
   also carries a light/dark theme so it works outside T3). Save it to
   `~/.claude/layered/<YYYY-MM-DD>-<slug>.html` and run `open <path>` so it lands in the
   default browser, where folds expand without limits. Link the absolute path in the reply.
2. **Inline scroll box (preview).** If the host has `html_render`, render the same
   content with the `.lr` container set to a fixed `height` (~560px) and
   `overflow-y: auto`, and call `html_render` with a height ~10px larger. Opening folds
   then scrolls inside the box instead of being clipped. Never rely on reserving the fully
   expanded height; at start L0 that leaves a mostly empty frame.

Content markup: `<h1>` = L0, `<p class="abstract">` = L1, `<h2>` + `<p>` per L2 section,
then for each section a `<details data-layer="3">` whose `<summary>` is
`<span class="tag">L3</span>` + the handle, with any `<details data-layer="4">` evidence
inside it (`<pre>` for logs, `<table>` for comparisons). Layers at or above `--start` are
open; deeper ones are not. Toolbar buttons let the reader change depth later.

Inline renders use only theme CSS variables (`--foreground`, `--muted-foreground`,
`--border`, `--primary`, `--secondary`, `--code-background`, `--radius`, `--font-sans`,
`--font-mono`); no fixed colors, no `vh` units, no background on `html`/`body`.

### D. Terminal (Claude Code CLI, no HTML)

Print L0 to the start layer as Markdown, write the standalone file as in A.1, and end with
the list of fold handles. When the user asks to open a handle ("expand rollout plan",
"L4 for benchmark"), print only that branch, verbatim from the saved tree, so later
expansions cannot contradict earlier ones.

### B. Markdown with `<details>` (GitHub, GitLab, Obsidian, docs)

Use the canonical source format from `info-layers` verbatim. Blank line after
`</summary>` and before `</details>`, or the Markdown inside will not render.

### C. `--flat` (plain terminals, commit bodies, anywhere HTML is stripped)

Headings instead of folds: `#` L0, lead paragraph L1, `##` L2 sections, `###` L3 handles,
L4 as fenced blocks under a `####` handle. Keep the handles as written so a reader can still
skim by depth.

### Start-layer variants (all renderers)

- `--start L1`: title and abstract open; one fold (`data-layer="2"`) labeled
  "Brief: <the section titles in a few words>" holds all L2 sections with their L3/L4 nested.
- `--start L0`: title only; one fold (`data-layer="1"`) labeled "Abstract" holds L1, and the
  "Brief" fold from the L1 variant sits inside it. Each layer unfolds from the one above.
- Toolbar buttons run from the start layer up to `--max` (so start L0 shows L0–L4, start L2
  shows L2–L4). Button n opens every fold with `data-layer <= n` and closes the rest.
- `--start L3` or `L4`: open down to that layer; fold only what is below it.
- Handles stay under ~60 characters and name the content, never the depth alone.

## Quality bar

- L1 alone must be a correct, complete answer.
- L2 alone must be enough to act on.
- Every expandable adds something not inferable from the text above it; otherwise cut it.
- L4 is verbatim. If you did not run or read it, it does not go in L4; say so in L2 or L3.
- Unverified claims are flagged at the layer where they are made, not hidden deeper.

## Related

- `info-layers` — the model this skill renders.
- Other consumers (PR descriptions, status updates) should follow the "Mapping layers onto
  other media" table in `info-layers` rather than copying this chat layout.
