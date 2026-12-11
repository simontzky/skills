---
name: swipe
description: Put a set of decisions in front of the user as swipeable cards (right = yes, left = no, up = written guidance, down = details) and get the answers back into this session. Cards form a tree, so an answer can unlock follow-up cards. In T3 Code the deck renders inline in the thread; elsewhere it opens in the browser. Use when the user invokes /swipe, says "swipe", "tinder", or "decision cards", or asks to be walked through several yes/no decisions quickly. Also use it unprompted when you have three or more yes/no decisions queued for the user; with one or two, ask in chat.
---

# Swipe

Turn pending decisions into a card deck, wait for the user to swipe through it, then act on
the result. `swipe.py` (next to this file, Python 3 standard library, macOS, Linux and Windows)
runs one small hub on `127.0.0.1:7391` that serves every deck under its own secret token. When
the machine is on Tailscale and has run `swipe.py expose` once, the same deck also works from a
phone or another computer, and its answers still come back to this session.

Below, `swipe.py` means `python3 <skill-dir>/swipe.py`; on Windows use `py -3` or `python`
instead of `python3`. `start` prints the exact `wait` command for this machine.

## 1. Write the deck

Do the research first. A card the user cannot answer without asking you something is a
failed card. Then write a JSON file (scratch directory, not the repo):

```json
{
  "title": "Save system migration",
  "cards": [
    {
      "id": "host-owned",
      "question": "Move world saves to the host only?",
      "context": "Clients keep character saves. World state stops syncing to them.",
      "details": "#### Why now\n...\n#### What each answer does\n...\n#### Evidence\n...",
      "tradeoffs": { "yes": ["one sync path to test"], "no": ["no migration work"] },
      "yes": "Host only",
      "no": "Keep synced",
      "recommend": "yes",
      "why": "removes the merge conflicts from the last two bug reports",
      "ifYes": [ { "id": "migrate-old", "question": "Migrate existing client copies?", "...": "..." } ],
      "ifNo": []
    }
  ]
}
```

| Field | Required | Shown | Purpose |
|-------|----------|-------|---------|
| `id` | yes | in the result | Stable handle, unique in the deck. |
| `question` | yes | card headline | One binary decision. Under about 80 characters. |
| `context` | no | card body | The one or two sentences needed to answer. |
| `details` | no | pull-down sheet | The full case for the decision. See "Writing `details`". |
| `tradeoffs` | no | pull-down sheet, top | `{"yes": [...], "no": [...]}`: short bullets, shown side by side. |
| `yes` / `no` | no | right / left option | What each direction means here. Default "Yes" / "No". |
| `recommend`, `why` | no | "Agent leans" line | Your pick (`yes` or `no`) and a one-clause reason. |
| `images` | no | card top, details sheet | Paths or URLs, or `{"src", "alt"}`. The first shows on the card; all show in the sheet. Tap to enlarge. |
| `ifYes` / `ifNo` | no | follow-up cards | Shown right after this card, only for that answer. |

`context`, `details`, `why` and `tradeoffs` items take light Markdown: paragraphs, `- ` and
`1. ` lists, `#### ` headings, `> ` quotes, `**bold**`, `` `code` `` and fenced code blocks
(a ` ```diff ` block colours `+` / `-` lines). `context` and `details` also take images,
`![caption](path-or-url)`; on a line of its own an image becomes a captioned figure. No tables
or links.

Images can be local files (relative to the deck file, or absolute), `https://` URLs or `data:`
URIs. Use them whenever the decision is visual: a screenshot, a mockup, a generated variant, a
chart. `start` embeds small files (up to 256 KB) in the page and serves larger ones from the
hub, so both reach a phone. `validate` fails on a missing file or a non-image type.

Rules for a deck that reads well:

- **One decision per card, two real options.** Name both in `yes` / `no` ("Ship now" /
  "Hold a week"), so a swipe never depends on parsing a negated question. Three or more
  options become a chain: ask the first, put the next under `ifNo`.
- **Model the tree.** A question that only matters after a certain answer goes in that
  answer's `ifYes` / `ifNo`, never at the top level with "if you said yes earlier". Top-level
  cards are independent and are asked in order, most consequential first.
- **Give every card `details`**, written to the template below, for someone who did not
  follow your work. `validate` warns when a card has none or under about 200 characters.
- **Recommend when you have a view**, and leave `recommend` out when you do not.
- **One deck per turn.** Collect every pending decision, whatever topic or source, into a
  single deck and a single `start`. Never run `start` more than once in a turn, and never
  render several decks side by side. Different topics are just more top-level cards; put the
  topic in a short `question` prefix or in `details` ("Release: ..."). If a deck from earlier
  in this conversation is still unanswered, run `swipe.py discard <session>` on it and fold its
  cards into the new deck rather than opening a second one.
- Keep any single path under about ten cards. Only if one deck would exceed about fifteen
  top-level cards, split by topic and ask the user which deck to do first, one at a time.

Check it with `swipe.py validate deck.json`. Errors fail it; warnings
(thin `details`) do not, but fix them unless the card really is self-explanatory.

### Writing `details`

The pull-down sheet is where the user checks your reasoning. Use these sections, in this
order, as `#### ` headings; drop one only when it has nothing true to say:

1. **Why now**: what forced the decision (a bug, a deadline, a blocked task). One or two lines.
2. **What each answer does**: the concrete result of YES and of NO: files touched, commands
   run, follow-up work, and what NO leaves in place. Show it in a fenced block: a
   before/after snippet, the diff, or the exact command.
3. **Trade-offs**: cost or effort, risk (what breaks and how badly), reversibility (how to
   undo and what that costs). Put the two-sided summary in `tradeoffs` too, three or four
   bullets a side, so the comparison reads at a glance.
4. **Evidence**: what you actually found: `path/file.ts:42` with what it shows, measured
   numbers, error text as a `> ` quote, prior art as a plain-text URL. If you have no
   evidence, write "No direct evidence; this rests on ..." and name the assumption. Never
   invent paths, numbers or quotes.
5. **Recommendation**: your pick in one line, and what would change it.

A good body (Markdown before JSON encoding; newlines become `\n`):

````markdown
#### Why now
Checkout times out under load; 41 of 1,203 orders failed yesterday.
#### What each answer does
- **Retry (yes)**: wrap the charge call in 3 retries with backoff and an idempotency key.
- **Fail fast (no)**: keep one attempt and show "try again" in the UI.
```diff
- const res = await psp.charge(order)
+ const res = await retry(() => psp.charge(order, { idempotencyKey: order.id }), { tries: 3 })
```
#### Trade-offs
- **Effort**: about 40 lines plus one test; no schema change.
- **Risk**: a double charge if the key is dropped; the PSP dedupes keys for 24 h.
- **Reversible**: yes, revert one commit.
#### Evidence
- `src/checkout/pay.ts:88`: single `await`, no catch.
> PSPTimeoutError: request exceeded 10000ms (41 occurrences, logs 2026-11-30)
#### Recommendation
Retry. Fail fast instead if the PSP cannot guarantee idempotency on this endpoint.
````

## 2. Show it and wait

```bash
python3 <skill-dir>/swipe.py start deck.json          # add --open to open the browser
```

This prints JSON with `session`, `url`, `inline_html`, `height`, `delivery`, the `wait`
command and `reachable_from_other_devices`. When that is `false` the deck works only on this
machine; see "Phones and other machines" before relying on it from a phone.

First show the deck. **T3 Code:** call `html_render` with `path` = `inline_html`, `height` =
`height`, and the deck title. Skip `html_preview`; the layout is fixed. **Anywhere else:**
start with `--open`, or give the user `url`. Then follow the `delivery` that `start` printed.

### `delivery: "thread"` (T3 Code): one tap, no question

`start` saw this T3 thread (`T3CODE_THREAD_ID`) and the `t3` CLI. When the user presses
**Send to agent** on the deck, the hub runs `t3 thread send` and the answers arrive in this
thread as the next message, starting your next turn. Do not ask a question and do not run
`wait`.

1. Mark the thread as waiting: `t3_thread_update` with `action: "rename"` and the title
   `⏳ <current thread title>` (read it with `t3_thread_read` if you do not know it). T3 has
   no "waiting for input" state an agent can set, so this prefix stands in for it.
2. End the turn with one short line: the deck sits above, and swiping it and pressing
   **Send to agent** hands the answers over. Do not restate the cards.
3. A message that starts with `[swipe] Answers from the deck` is the user's answers, sent
   by the deck: remove the `⏳ ` prefix from the title, then act on them (section 3). One
   that starts with `[swipe] The user DISCARDED the deck` means no answers: remove the prefix
   and continue without them.
4. If the user writes in chat instead, the deck is still open: remove the prefix, run
   `swipe.py discard <session>` and follow what they wrote.

If the page says the answers could not be pushed into the thread, the user will tell you
"deck sent": run `swipe.py wait <session> --timeout 5` and act on the result. `start
--deliver wait` forces the question flow below; `--deliver thread` fails instead of falling
back.

### `delivery: "wait"`: ask, then read

1. In the same turn, ask one question with the host's question tool (`AskUserQuestion`).
   The pending question is what marks the thread as waiting for the user; a background
   `wait` shows it as working. Name the deck in the question and say it sits above it.
   Options: **Deck sent** and **Answer in chat instead**. Do not restate the cards.
2. On **Deck sent**, run `swipe.py wait <session> --timeout 5` to read the answers. On
   any other answer, run `swipe.py discard <session>` and follow what the user wrote.

Only without a question tool: run the `wait` command in the background (25 minutes by
default, `--timeout <seconds>` changes that), end the turn with the `url`, and let its
exit bring you back.

## 3. Act on the result

`wait` prints one line per decision, indented by depth, and the path to the full JSON
(`decisions[]` with `id`, `answer`, `choice`, `note`, `parent`; `unanswered[]` with a reason):

```
Swipe deck "Save system migration": completed, 3 answered
- [YES] host-owned: Move world saves to the host only? -> Host only
  - [NO] migrate-old: Migrate existing client copies? -> Start fresh
    guidance: keep a backup zip for one release
- [NOTE] ui-copy: Rename "World" to "Realm" in menus?
  guidance: ask Jana, not my call
Unanswered:
- ui-icons: Swap the menu icons too? (waits on guidance for ui-copy)
```

- `YES` / `NO` are decisions. Carry them out without asking again.
- `guidance` under a `YES` / `NO` is a condition on that answer. Honour it.
- `NOTE` means the user declined both options and wrote what they want instead. Its
  follow-up cards were skipped. Treat the note as an instruction, and if it leaves a
  decision open, ask again in chat or in a new, smaller deck.
- `Unanswered` cards were not decided. Do not assume an answer for them.

Start by telling the user in a few lines what you understood and what you are doing about it.

## Discarding a deck

A rendered deck stays in the thread forever, so mark it dead explicitly. A deck is
`open`, `answered` or `discarded`; `swipe.py status <session>` prints which.

- **Discard every deck you stop using**: superseded by a merged deck, the user chose
  **Answer in chat instead**, or the question went stale. `swipe.py discard <session>`
  closes the server and marks it. An already answered deck keeps its answers.
- **The user can discard from the deck itself** with the "discard deck" link under the
  cards. Open frames flip to a "Deck discarded" panel within a few seconds.
- **`wait` exits 4** when the deck was discarded or expired: no answers exist, so do not act on it and
  do not assume a default. Ask again in chat or in a new deck if the decision still matters.
- Before reusing an older deck's answers later in the conversation, run `status` on it.

## Phones and other machines

The deck page sends answers to the first address that answers: the hub's tailnet HTTPS address
when there is one, then `127.0.0.1`. So the setup lives on the machine that runs the agent, and
works the same whether that is this laptop, a desktop or a linked remote environment:

1. `swipe.py doctor` reports the hub, the public address and whether Tailscale is installed.
2. If `public_url` is empty and Tailscale is there, ask the user before running
   `swipe.py expose` (it publishes the hub on their tailnet only, over HTTPS, on port 8443;
   `--https <port>` picks another). It is a one-time, persistent `tailscale serve` setting;
   `tailscale serve --https=8443 off` undoes it. The tailnet needs HTTPS certificates enabled.
3. Without Tailscale, set `SWIPE_PUBLIC_URL` to any HTTPS address that proxies to
   `127.0.0.1:7391` (a reverse proxy or tunnel). `SWIPE_PORT` moves the hub off 7391.

Every deck after that is reachable from the phone: the inline deck in T3 Code, and `url` in a
mobile browser. Answers from the phone land in the same thread, so the agent continues
without the user going back to the desktop.

The hub stops itself ten minutes after the last open deck closes and `start` restarts it.
Decks expire after 24 hours (`start --ttl <seconds>`); `wait` then exits 4 like a discard.
Session files live in `~/.cache/swipe-skill` (`%LOCALAPPDATA%\swipe-skill` on Windows,
`SWIPE_HOME` overrides).

## When it does not come back

- **`wait` exits 3** (nothing submitted): it prints any partial progress, which is not a
  submitted answer. After **Deck sent**, the user most likely skipped **Send to agent** on
  the review screen: say so and ask the question again. Do not act on partial progress.
- **The page says "Copy this into the chat"**: the device could not reach the hub at any
  address, usually a phone before `swipe.py expose` was run. The user pastes the same text as
  a message; treat it exactly like `wait` output and run `swipe.py discard <session>`. Then
  offer to set up phone access (see "Phones and other machines").
- **No Python or no way to show a page**: ask the same questions with the host's question
  tool, parents before their follow-ups.
