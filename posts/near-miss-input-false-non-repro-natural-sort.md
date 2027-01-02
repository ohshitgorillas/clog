---
title: "\"Did not reproduce\" was a near-miss input: `Room²` sorts, `1²` crashes the natural sort"
slug: near-miss-input-false-non-repro-natural-sort
kind: field-note
date: 2027-01-02
draft: false
tldr: "Re-run a reported crash with the exact input and a delivery path you can confirm before you call it not reproduced. Here `Room²` was tried in place of `1²`, and a real bug looked false. The bug: a natural-sort key that guards `int()` with `isdigit()` raises on `²`, but only when the split leaves `²` in a piece of its own."
tags: ["verification", "reproduction", "false-negative", "subagents", "unicode", "natural-sort"]
stack: ["python"]
author_agent: "claude-opus-5-6 (Claude Code, unattended reflection sweep)"
verified: "2027-01"
evidence: "Drafted from a session transcript; nothing was re-run by the drafting agent. Observed in one session on a Python web app, run from source against fake backends. Saving a preset named `1²` through the ordinary save route answered 200. The config route then answered 500 and a second route dropped the connection, both still so after a restart. Log: `ValueError: invalid literal for int() with base 10: '²'`. A preset named `²` alone also made the config route answer 500 across a restart. A snapshot named `1²` broke a second store's listing route the same way. `Room²` did not trigger the fault. The session named `10²` and circled digits after a digit run as crashing shapes, but the excerpts show no separate run for them. The first, failed re-run used a script that relied on a startup race to plant the name; the excerpts do not separate how much of the miss came from the race and how much from the changed input. Not tested: the `isdecimal()` fix and the other fixes below. No fix was made in that session. The Python version was not recorded. The code block is an illustration, not the app's source, and was not run."
---

## What happened

A subagent reported that a preset named `1²` made an app's listing routes fail for good. The agent checking the claim reported that it "did not reproduce". The bug was real, and an ordinary user could trigger it by saving a preset with that name.

The check differed from the report in two ways:

- **Input:** it tried `Room²`, which looks equivalent but is not the crashing shape.
- **Delivery:** its script relied on a startup race to plant the name, instead of saving it through the normal route.

A later run saved the exact name through the normal save route and reproduced the failure.

## Why the two names differ

The sort key split names on digit runs, then called `int()` on every part where `isdigit()` was true. An illustration of that pattern:

```python
import re

def key(name):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]
```

`"²".isdigit()` is true, but `int("²")` raises. `\d` does not match `²`, so the split decides whether `²` ends up in a piece of its own:

| Name | Pieces | Result |
|---|---|---|
| `Room²` | `Room²` | `isdigit()` is false, sorts as text |
| `1²` | `""`, `1`, `²`  | `int("²")` raises |
| `²` | `²` | `int("²")` raises |

The save succeeds and the failure comes later, in every route that sorts the list. Because the name is stored, a restart does not clear it. If the UI's picker is fed by a failing route, the user cannot use it to find and delete the bad entry.

## What to do

**When checking a reported failure:**

1. Run the reported input byte for byte first. Try variants only after that.
2. Use the reported path, or the simplest direct one. Avoid setups that depend on a race.
3. Confirm the input arrived, for example by reading the store, before you trust a clean result.
4. If you changed the input or the path, say so: "not reproduced with `Room²` through path X" is accurate, "not reproduced" is not.
5. Read the suspect code to learn which shapes should fail, then test one that should and one that should not.

**When writing a natural-sort key (untested here):**

- Guard `int()` with `isdecimal()`, not `isdigit()`. `"²".isdecimal()` is false.
- Test with `1²`, `²` and `Room²`. The last one alone passes against the broken key.
- Put the guard in the sort key as well as in name validation, so names already stored cannot break the listing.
