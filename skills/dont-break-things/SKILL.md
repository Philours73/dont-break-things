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

**The last commit (`HEAD`) is the validated contract.** Every change either *targets* an existing behavior because the request asks for it, or leaves that behavior exactly as it was for every caller. There is no third category. A request targets a behavior where it names it, or everywhere when it asks to fix or remove the function itself: carry that out in full. This method only guards what the request does not ask to change.

## 1. Before editing: map the impact

For each existing symbol you will touch, write a short impact map in your plan:

| Symbol | Target or collateral | Dependents (`git grep -nw <name>`) | Contract to keep |
|---|---|---|---|

- **Target**: the request explicitly asks to change its behavior.
- **Collateral**: you touch it only to make the target work. Its observable behavior must not change.

## 2. Pick the least invasive strategy

For a collateral change, take the first rung that works. For a target, go to rung 4: an opt-in parameter that keeps the old default does not do what was asked.

1. **Pure addition**: new function, file or branch; nothing existing changes.
2. **Compatible extension**: new optional parameter whose default reproduces the old behavior exactly.
3. **Wrapper or adapter**: the new behavior wraps the old one; the old entry point stays.
4. **Targeted modification**: change the code, then update every dependent from the map that should get the new behavior, and only those.
5. **No non-breaking path, and the request does not target that behavior**: stop and ask the user, naming what would break and the options.

```ts
// Request: "let formatPrice handle other currencies"
formatPrice(amount, currency)          // ❌ breaks every existing caller
formatPrice(amount, currency = "EUR")  // ✅ existing callers unchanged
```

## 3. While editing: the sentinel

`scripts/sentinel.py` (next to this file) compares the working tree with `HEAD`: removed or renamed symbols still referenced (in code, or by name in config and strings), incompatible signatures, deleted tests, fewer assertions. It is static (regex + `git grep`) and never runs tests or builds.

- **Claude Code**: runs by itself after each edit and before you finish (always with the plugin, otherwise once this skill is loaded). Before you finish, it asks only about callers you never opened.
- **Codex and other agents**: if the request came with a `dont-break-things:` reminder, the plugin's hooks are on: they check after each edit and before you finish, so act on their reports instead of running the script. Without that reminder, run `python3 <directory of this SKILL.md>/scripts/sentinel.py` after each batch of edits. Exit code `2` means a contract is broken.

| Signal | Do this |
|---|---|
| `[BREAKING]` removed or renamed, still referenced | It is in use, so it is not dead: restore it or keep an alias. If the request renames it, update every listed reference. Delete a usage only when the request asks to remove what it does. |
| `[BREAKING]` incompatible signature | Make the new parameters optional with the old default, or add a new function. |
| `[BREAKING]` test deleted or assertions reduced | Restore the test. Change a test only when the request targets that behavior, and say so. |
| `[CHECK]` body changed or signature extended | Each listed usage keeps its old behavior unless the request asks to change it there: it names that place, or asks to fix that function itself. When the request names the function, its new behavior is the point: give the old one back only to usages that need it. |

The sentinel is a net, not a proof. Changes inside a body (defaults, return shape, side effects, ordering, error handling) are yours to check against the impact map.

## 4. Before handing back

- Read `git diff HEAD` against the impact map: every collateral change is behavior-neutral.
- No `[BREAKING]` left, and every caller the final sweep lists is confirmed.
- Tests covering the dependents are the strongest proof: run them when your instructions allow it.
- Report what changed on purpose, what was preserved, and what you could not verify.

## Red flags

| Thought | Reality |
|---|---|
| "Nobody calls the old signature" | You have not grepped. Grep. |
| "I'll fix the callers afterwards" | Until then the code is broken, and "afterwards" gets dropped. |
| "This test is outdated, I'll relax it" | A weakened test is a hidden regression. |
| "Cleaner to rename it while I'm here" | Unrequested renames break callers. Keep the old name working. |
| "The new default is better" | Unless the request asks for it, the old default is the contract. Opt in, don't switch. |
| "It's just a refactor" | Refactors are where behavior drifts silently. Same map, same rules. |
