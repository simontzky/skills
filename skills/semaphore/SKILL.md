---
name: semaphore
description: Add a compact traffic-light block showing how shippable each pull request is (one linked line per PR with colour counts, every red and yellow item, and green items only in the turn they turned green) whenever a turn changed that PR's readiness - commits pushed, CI finished, a review arrived, a blocker appeared or was cleared, the user confirmed a check. Project agnostic. Use when that happens, when the user invokes /semaphore, or asks "can we ship/merge this". Do not use for turns that left every PR's readiness unchanged.
---

# Semaphore

A few lines at the end of a reply that say how close each PR is to shipping and what is still open. It is a glance,
not a summary: the prose above it explains, the block only shows the state.

## When

Only when this turn changed how ready a PR is to merge or ship:

- commits pushed to it, or its scope changed;
- CI or a test run finished;
- a review arrived (human, council, bot);
- a blocker appeared or was cleared, including the user confirming a manual check.

Not for questions, explanations, planning, or work that hasn't touched a PR yet. A branch
counts as a PR once it is meant to become one. On `/semaphore` or "can we ship?", show it
regardless, rebuilt from the whole thread, after checking CI and PR state where you can.

## The block

Always the last thing in the reply, after the prose. No bullets, no headers: one line per
PR, then one line per item under it.

```markdown
🚦 [#185](https://github.com/org/repo/pull/185) 🔴0 🟡3 🟢4\
🟡 AWS region check: **you** compare with `AMP_QUERY_ENDPOINT` in Vercel\
🟡 First real run: not run against AWS yet\
🟡 Backoff change: CI pending\
🟢 Stalled-request timeout: re-reviewed

🚦 [#186](https://github.com/org/repo/pull/186) 🔴0 🟡2 🟢3\
🟡 Base branch: merge #185 first\
🟡 Backoff change: tests pass locally, not reviewed
```

- **Line breaks:** end every line except the last of a PR group with a backslash `\`
  (a Markdown hard break), so the lines stay separate without bullets. Plain consecutive
  lines would be joined into one paragraph. One blank line between PRs.
- **PR line:** 🚦, the PR as a Markdown link to its full URL (`[#185](https://…/pull/185)`)
  so it stays a clickable deep link, then the colour counts over all its items. Never put
  the link in backticks. A branch with no PR yet: its name in backticks. No verdict word:
  the counts and the items say it.
- **Item lines:** colour, a short stable name, then what is missing or who acts
  (**you** / **me** / outside party). Under ~12 words. Red first, then yellow, then green.
- **Red and yellow items are always listed**, every turn the block appears, changed or not.
- **Green items show once**, in the turn they turned green (or were touched again). After
  that they are only in the 🟢 count. To know which greens are new, compare with the
  previous semaphore block in this thread; with no earlier block, list no greens.
- **Stable names:** keep each item's name identical across turns, so the user sees it
  move from 🟡 to 🟢 rather than a new item appear.
- All red and yellow cleared and no new greens: the PR line alone.
- Nothing else goes in the block: no greys, no follow-ups, no evidence lists.

## Colours

| | Means | Line says |
|---|---|---|
| 🔴 | The PR must not merge until this is resolved. | Who acts (**you** / **me** / outside party) and what. |
| 🟡 | Done but unproven, partly done, or a risk the user can knowingly accept. | What would make it green. |
| 🟢 | Done and verified: tests or CI cover it, reviewed, ran for real, or the user confirmed. | Shown once when it turns green: the evidence. |

- **No evidence, no green.** Pushed or "should work" is yellow. Local tests are green only
  for what they exercise; if the risk is in real infrastructure, it stays yellow.
- **Red is rare.** If you can clear it yourself this turn, do it instead of listing it.
  An acceptable risk is yellow.
- **Stable names** across turns, so the user sees an item move rather than reappear.
- Parked follow-ups and out-of-scope items are not readiness; leave them to the prose.
