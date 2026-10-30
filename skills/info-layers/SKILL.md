---
name: info-layers
description: The information-layering model (L0 title → L4 raw logs). Defines what belongs on each layer, how layers nest, and the consistency rules between them. Load this whenever content must be produced at several zoom levels at once — a layered chat answer, a PR description, a status update, a report. Other skills (layered-response, PR writers, etc.) consume this one; it does not render anything itself.
---

# Information layers

A piece of content is written once as a **tree of five layers**. Each layer is a complete,
standalone account of the same subject at a different zoom. A reader picks the layer they
need and opens the next one only where they want more.

| Layer | Name | Shape | Answers |
|------:|------|-------|---------|
| L0 | Title | ≤ 10 words, one line | What is this about and what is the outcome? |
| L1 | Abstract | One paragraph, 2–4 sentences | What is the answer, the main reason, the main caveat? |
| L2 | Brief | 3–6 short sections, each 1–3 paragraphs | What do I need to know to act or decide? |
| L3 | Breakdown | Per section: steps, options, plan, owners, risks | How exactly, in what order, by whom, what could go wrong? |
| L4 | Ground truth | Logs, commands, diffs, file:line refs, measurements, quotes | What is the raw evidence behind L3? |

## What belongs on each layer

**L0 — Title.** Names the subject *and* the verdict or state. "Rate limiting: use the gateway,
not the app" beats "Rate limiting". No trailing period. Never a question unless the content is
genuinely undecided.

**L1 — Abstract.** The whole thing for someone who will read nothing else. Order: answer,
why, caveat or next step. No lists, no code, no numbers unless the number *is* the answer.

**L2 — Brief.** The default reading layer. Split into sections by *aspect* (approach,
trade-offs, cost, risks, next steps), not by chronology. Each section must be understandable
without its L3. Prose first; a short list is fine when items are truly parallel. Still no raw
logs or long code.

**L3 — Breakdown.** Hangs off a specific L2 section. This is where plans live: numbered steps,
rejected alternatives and why, acceptance criteria, and when agents or people hand work to
each other, the **succession plan** — who/what runs first, what it must produce, who picks it
up, what "done" means for each hop. Tables and short code snippets are fine here.

**L4 — Ground truth.** Hangs off a specific L3 item. Verbatim evidence: command transcripts,
log excerpts, diffs, measurements, source quotes, `path:line` references. Never paraphrase on
L4; if it was observed, show it. If nothing was observed, the layer is simply absent.

## Structure rules

1. **Tree, not list.** L0 has one L1. L1 has one L2. Each L2 *section* may have its own L3.
   Each L3 *item* may have its own L4. Expansions are local: opening one section's L3 must
   not be required to understand another section.
2. **Shallower is always complete.** A reader who stops at any layer has the truth, just with
   less resolution. Deeper layers add detail; they never add a *new conclusion*. If writing L3
   changes your mind, go back and fix L0–L2.
3. **Deeper is always supporting.** Every claim at Ln is backed at Ln+1 or flagged as
   unverified at Ln itself. Don't bury an "I didn't check this" inside L4.
4. **No padding.** Omit a layer or an expansion that would only repeat the layer above.
   An empty L4 is better than an invented one.
5. **Label expansions by content, not by depth.** The handle that opens an expansion says
   what is inside: "Rollout steps and owners", "Benchmark output (3 runs)", not "More" or "L3".
6. **Same voice at every layer.** Facts and decisions, past tense for what happened, imperative
   for steps. Don't get chattier as you go deeper.

## Canonical source format

Write the tree as Markdown with nested `<details>` blocks. This is what consumers parse or
copy from, so keep the markers exact:

```markdown
# <L0 title>

<L1 abstract paragraph>

## <L2 section title>
<L2 section body>

<details><summary><L3 handle></summary>

<L3 content for this section>

<details><summary><L4 handle></summary>

<L4 evidence>

</details>
</details>

## <next L2 section>
...
```

Rules for the markup: blank line after `<summary>…</summary>` and before `</details>`
(otherwise Markdown inside does not render); one `<details>` per expansion; never nest
deeper than L4.

## Mapping layers onto other media

Consumers choose a **start layer** (what is visible by default) and a **max layer**
(what is included at all), then map the rest onto the medium's own collapse mechanism.

| Medium | Visible | Collapsed / linked | Dropped |
|--------|---------|--------------------|---------|
| Chat answer (default) | L0–L2 | L3, L4 as `<details>` | — |
| Pull request | L0 = title, L1 = first paragraph, L2 = body | L3 = `<details>` sections, L4 = CI links / collapsed logs | — |
| Commit message | L0 = subject, L1 = body | — | L2+ |
| Slack / status update | L1 | L2 in thread | L3+ |
| Written report / doc | L0–L3 as headings | L4 as appendix | — |
| Handoff to another agent | L0–L3 (plan is the point) | L4 attached as files | — |

When a consumer skill asks for layers, produce the full tree first (to the max layer it
needs), then let it slice. Do not write the medium-specific version directly; that is how
the layers drift apart.
