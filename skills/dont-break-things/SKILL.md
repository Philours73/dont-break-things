---
name: dont-break-things
description: Use when changing code that already exists and is committed in a git repository - adding a feature, fixing a bug, refactoring, integrating, renaming or deleting code, changing a function's signature, default values or behavior - whenever a change could silently break callers, weaken tests or alter behavior that already works (regressions, side effects, breaking changes).
hooks:
  PostToolUse:
    - matcher: "Edit|Write|MultiEdit|NotebookEdit|Bash|Read"
      hooks:
        - type: command
          command: 'f="${CLAUDE_PLUGIN_ROOT}/scripts/sentinel.py"; [ -f "$f" ] || f="${CLAUDE_PLUGIN_ROOT}/skills/dont-break-things/scripts/sentinel.py"; [ -f "$f" ] && python3 "$f" hook-post; exit 0'
          timeout: 15
  Stop:
    - hooks:
        - type: command
          command: 'f="${CLAUDE_PLUGIN_ROOT}/scripts/sentinel.py"; [ -f "$f" ] || f="${CLAUDE_PLUGIN_ROOT}/skills/dont-break-things/scripts/sentinel.py"; [ -f "$f" ] && python3 "$f" hook-stop; exit 0'
          timeout: 15
---

# Don't Break Things

**The last commit (`HEAD`) is the validated contract**, and so is work you find uncommitted when you start: it is the user's, never discard it unless asked. A change either *targets* a behavior because the request asks for it (it names it, or asks to fix or remove that function itself), and then you carry it out in full, or it leaves that behavior exactly as it was for every caller. This method only guards what the request does not ask to change.

## Before editing

For each existing symbol you will touch, list its dependents (`git grep -nw <name>`) and note whether the request targets it or you touch it only as collateral.

## Least invasive change

For collateral code, take the first rung that works. For a target, go to rung 4: an opt-in parameter that keeps the old default does not do what was asked.

1. Pure addition: new function, file or branch; nothing existing changes.
2. Optional parameter whose default reproduces the old behavior exactly: `formatPrice(amount, currency = "EUR")`, not `formatPrice(amount, currency)`.
3. Wrapper or adapter; the old entry point stays.
4. Change the code, update the dependents that should get the new behavior, and give the old one back to those that need it.
5. No non-breaking path, and the request does not target that behavior: ask the user, naming what would break.

## The sentinel

`scripts/sentinel.py` (next to this file) compares the working tree with `HEAD` (with the hooks, with the session's start) with regex and `git grep`, never running tests, and says what to do with each `[BREAKING]` or `[CHECK]` finding.

- **Claude Code**: runs by itself after each edit and before you finish (always with the plugin, otherwise once this skill is loaded). Before you finish, it asks only about callers you never opened.
- **Codex and other agents**: if the request came with a `dont-break-things:` reminder, the plugin's hooks are on: they check after each edit and before you finish, so act on their reports instead of running the script. Without that reminder, run `python3 <directory of this SKILL.md>/scripts/sentinel.py` after each batch of edits. Exit code `2` means a contract is broken.

It is a net, not a proof: changes inside a body (defaults, return shape, side effects, ordering, error handling) are yours to check against the dependents you listed.

## Before handing back

- Read `git diff HEAD`: every collateral change is behavior-neutral, no `[BREAKING]` is left, and every caller the final sweep lists is confirmed.
- Run the tests covering the dependents when your instructions allow it.
- Report what changed on purpose, what was preserved, and what you could not verify.

## Red flags

- "Nobody calls it": you have not grepped.
- "I'll fix the callers afterwards": until then the code is broken, and "afterwards" gets dropped.
- "This test is outdated": a weakened test is a hidden regression. Change a test only when the request targets that behavior, and say so.
- "Cleaner to rename it while I'm here", "it's just a refactor": keep the old name working; refactors are where behavior drifts.
- "The new default is better": unless the request asks for it, the old default is the contract.
