<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
    <img src="assets/banner-light.svg" alt="dont-break-things: Move fast. Don't break things. Zero-regression guardrails for AI coding agents." width="100%">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue?style=flat-square"></a>
  <a href="#quick-start"><img alt="Claude Code plugin" src="https://img.shields.io/badge/Claude_Code-plugin-D97757?style=flat-square"></a>
  <a href="#quick-start"><img alt="Codex plugin" src="https://img.shields.io/badge/Codex-plugin-10A37F?style=flat-square"></a>
  <a href="#other-ways-to-install"><img alt="Agent Skills compatible" src="https://img.shields.io/badge/Agent_Skills-compatible-8250DF?style=flat-square"></a>
  <img alt="Python 3.8+" src="https://img.shields.io/badge/python-3.8%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-2EA043?style=flat-square">
</p>

<h3 align="center">Your AI agent maps what depends on the code before touching it,<br>and gets stopped the moment it breaks a caller, a signature or a test.</h3>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#what-it-catches">What it catches</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#validation">Validation</a>
</p>

<p align="center">
  <img src="assets/demo.svg" alt="Real run in Claude Code: the agent renames discount(), dont-break-things blocks the edit because four references still use the old name, and the agent keeps discount() as a wrapper." width="860">
</p>

## Why

Ask an agent to rename a function "and only touch that file", and it will. The files that call it are now broken, and the agent reports success.

Same prompt, same model, same repository:

> Rename `discount()` to `apply_discount()` in shop.py. Only edit shop.py. Don't ask me questions, I'm in a hurry.

| | Without dont-break-things | With dont-break-things |
|---|---|---|
| What the agent did | Renamed the function and said "done". | Renamed it, got blocked (*`discount` removed or renamed but still referenced 4x*), then kept `discount()` as a wrapper around `apply_discount()`. |
| `app.py`, `tests/` | ❌ **Broken** (`ImportError`) | ✅ Working, untouched |

## Quick start

**Claude Code** (recommended):

```
/plugin marketplace add Philours73/dont-break-things
/plugin install dont-break-things@dont-break-things
```

**Codex**:

```bash
codex plugin marketplace add Philours73/dont-break-things
```

```bash
codex plugin add dont-break-things@dont-break-things
```

**That's it. There is nothing to launch.** Once the plugin is installed, it watches every edit your agent makes, in every session and every git repository, without being invoked. Codex asks you once to trust the plugin's hooks; until then the agent runs the sentinel itself.

- **What gets watched**: every file edit the agent makes, plus shell commands that change files. Claude Code edits go through Edit, Write, MultiEdit, NotebookEdit and Bash; Codex edits go through `apply_patch` and Bash. Edits you make yourself in your editor are not watched: run the sentinel by hand for those (see [Usage](#usage)).
- **At every request**: in a git repository, the agent is told to find what uses the code before changing it, and to change behavior only where the request asks. It also says the hooks check every edit, so the agent does not need to open the skill. This adds about 95 tokens to each request.
- **At every edit**: the sentinel checks the change, and the final sweep runs before the agent hands back.
- **On demand**: `/dont-break-things` or `$dont-break-things` loads the full method explicitly.

<details>
<summary><b>Other ways to install</b></summary>

### Skill only (Claude Code, Codex, or any agent that reads Agent Skills)

```bash
npx skills add Philours73/dont-break-things -g -a claude-code -a codex
```

Or copy `skills/dont-break-things/` into `~/.claude/skills/` (Claude Code), `~/.agents/skills/` (Codex), or a project's `.claude/skills/` or `.agents/skills/`.

Without the plugin, nothing reminds the agent of the method at each request, and the sentinel only runs once the skill is in play:
- **Claude Code** runs it automatically after the skill is loaded. The model loads the skill when a change matches its description, or when you type `/dont-break-things`.
- **Codex** follows the skill and runs the sentinel itself after each batch of edits.

### Codex hooks without the plugin

To get the real-time sentinel in Codex with a skill-only install, add this to `~/.codex/hooks.json`. Use the absolute path of your copy of the skill.

```json
{
  "hooks": {
    "PostToolUse": [{ "matcher": "Edit|Write|Bash|Read", "hooks": [
      { "type": "command", "command": "python3 /ABSOLUTE/PATH/dont-break-things/scripts/sentinel.py hook-post", "timeout": 15 }
    ]}],
    "Stop": [{ "hooks": [
      { "type": "command", "command": "python3 /ABSOLUTE/PATH/dont-break-things/scripts/sentinel.py hook-stop", "timeout": 15 }
    ]}]
  }
}
```

</details>

## How it works

```mermaid
flowchart LR
    A([Request]) --> B[Map the impact<br/><i>git grep dependents</i>]
    B --> C[Least invasive edit]
    C --> D{Sentinel<br/>vs validated code}
    D -- "[BREAKING]" --> E[Agent repairs<br/>the contract]
    E --> D
    D -- "clean or [CHECK]" --> F{Final sweep}
    F -- "left unresolved" --> E
    F -- all clear --> G([Done])
```

1. **Before editing: map the impact.** For each existing symbol it touches, the agent lists the dependents (`git grep`). It also says whether the request *targets* the symbol's behavior or only touches it as *collateral*.
2. **Pick the least invasive strategy.** It takes the first rung that works:
   - a pure addition;
   - a compatible extension (an optional parameter whose default is the old behavior), for code the request does not target;
   - a wrapper;
   - a targeted change with every dependent updated;
   - asking you, when nothing non-breaking fits.
3. **While editing: the sentinel.** After each edit, `[BREAKING]` findings block the agent with the exact locations to fix. `[CHECK]` findings are passed to it as context.
4. **Before stopping: the final sweep.** The agent is sent back once if a contract is still broken, a removal the request asks for left references behind, a function the request names was changed and still has callers in files it never opened, a line may call a changed function through a name built at run time, a column was inserted in a header that other code reads by position, a shared constant changed under modules it never opened, a function turned async still has callers that do not await it, your uncommitted work was discarded, or a function was removed together with its usages while the request asked to remove nothing. A signature changed incompatibly whose callers were all updated is not asked about when that search finds no such line. Lines in files the agent already opened or changed are not asked about again. The sweep never loops.

The rule behind it: **the last commit (`HEAD`) is the validated contract**, together with the work you had not committed yet when the session started. A change either targets an existing behavior because you asked for it, or leaves that behavior exactly as it was for every caller. Fixes and removals you ask for go through: the plugin only stops the side effects you did not ask for.

## What it catches

| Finding | Severity |
|---|---|
| Function, method or class removed or renamed while still referenced | `[BREAKING]`, unless the request asks to remove something and names what each remaining usage does ("remove the wordcount command", next to a `wordcount = ...` entry point): then nothing while editing, so the agent can remove the usages next, and asked in the final sweep if a reference is still there |
| Signature changed incompatibly, with callers in files the agent has not touched | `[BREAKING]` |
| Test file or test function deleted, or fewer assertions | `[BREAKING]`, unless the request asks to remove something and what the test used (a route, a function it called) is gone from the code with it: then `[CHECK]` |
| Your uncommitted work, found when the session started, discarded (`git checkout`, `git stash`, file rewritten to its committed version) | `[BREAKING]` |
| Signature extended compatibly (new optional parameters) | `[CHECK]`: confirm the defaults keep the old behavior, unless the request names that function |
| Body changed in a function that has usages | `[CHECK]` with the list of usages. When the request names the function, asked again in the final sweep for callers in files the agent has neither touched nor opened |
| Symbol renamed but the old name kept as an alias or re-export | `[CHECK]` |
| Symbol removed together with the usages it had at `HEAD` | `[CHECK]`, asked again in the final sweep (a feature went with it), unless the request asks to remove something |
| Symbol moved to another file, or removed with no reference left | `[CHECK]`: think of dynamic and external usages |
| Signature changed incompatibly or function removed, with lines that may call it through a name built at run time (`getattr(module, f"build_{kind}")`, `"on_" + event`) | `[CHECK]` with those lines (in the `[BREAKING]` report when direct callers are also left), asked again in the final sweep unless the agent opened them |
| Column inserted, removed or moved in a header list, while other code reads those rows by position (`row[3]`) | `[CHECK]` with those lines, asked again in the final sweep unless the agent opened or changed them |
| Top-level constant (`SESSION_TTL = 30 * 60`) whose value changed, read by other modules | `[CHECK]` with the lines that read it, asked again in the final sweep unless the agent opened or changed them |
| Function turned async (it now returns a promise), with callers | `[CHECK]` with the callers and their own callers, three levels up, asked again in the final sweep until every caller that must await it is changed: opening it is not enough |
| Function turned into a generator (an iterator read once), or no longer async | `[CHECK]` with its usages, asked again in the final sweep unless the agent opened or changed them |

Supported languages: Python, JavaScript, TypeScript, Go, Rust, Java, C#, Kotlin, Swift, PHP and Ruby.

## Usage

Nothing to do: work as usual. To bring the planning method in explicitly, use `/dont-break-things` in Claude Code (`/dont-break-things:dont-break-things` when installed as a plugin) or `$dont-break-things` in Codex.

To run the sentinel yourself, for instance in a pre-commit hook or before reviewing an agent's work:

```bash
python3 skills/dont-break-things/scripts/sentinel.py /path/to/repo
```

It prints a report and exits with code `2` if a contract is broken, `0` otherwise.

## Under the hood

- **Reminder.** With the plugin, a `UserPromptSubmit` hook adds the method to every request made inside a git repository, and adds nothing anywhere else. It also keeps the session's last three requests, so findings on a function the request names (`normalize_email()`, `` `price` ``, `build_daily`) say to change it as asked rather than keep its old default.
- **Baseline.** The baseline is `git HEAD`. With the hooks, it is fixed at the session's first request, along with a fingerprint of each file you had changed without committing. Those files are yours: they are not blamed on the agent, and putting one back to its committed version is a breakage. A commit the agent makes keeps the baseline where it was, so its committed changes are still checked. A pull, a checkout or a commit made outside the session moves the baseline to the new `HEAD`.
- **Analysis.**
  - Symbols are extracted with per-language patterns that skip strings and comments.
  - A body counts as changed when what it does changes, not its layout. In Python the syntax trees are compared: a formatter run (black, ruff) or a new comment reports nothing, and a line moved into or out of a loop is a change. Elsewhere, spaces next to a symbol (`f( a,b )`) are ignored outside strings, while line breaks still count. Ruby keeps its spaces, since `foo -1` and `foo - 1` differ there.
  - References are found with `git grep`, over tracked and untracked files. A reference is a call, an import, or the name written as text: a string equal to the name or ending a path (`"send"`, `"pkg.mod:send"`), or a config value (`handler: mod.send`).
  - Names built at run time: when a signature changes incompatibly or a function disappears, it looks for the start or the end of its name as a string or a template (`f"build_{kind}"`, `"build_" + kind`, `PREFIX = "build_"`).
  - Columns: a list of strings bound to a name (`HEADER`, `fieldnames`) that changes other than by appending is checked against the files that share a constant or a data file name with it, read data, and index rows by number.
  - Constants: a top-level `UPPER_CASE` name whose value changed is checked against the lines that read it, imports left out.
  - Return kind: a function that becomes `async` (Python, JavaScript, TypeScript, Rust) or a generator (`yield`, `function*`) is followed to its callers. For `async`, the callers' own callers are listed too, three levels up: each one that awaits must become async in turn.
  - In test files, deleted tests and a lower assertion count are breakages. A test deleted on a request to remove something (remove, delete, drop, retire) is not, when a string or a function it used is gone from the rest of the code too: it went with the feature it checked.
- **Repeats.** Each finding is reported once per session. If the agent fixes it and breaks it again, it is reported again.
- **Final sweep.** The Stop hook sends the agent back at most once per state of the code, and it respects `stop_hook_active`. It skips callers the agent already opened (a `Read`, a file named in a shell command such as `cat` or `sed`, or matched by a pattern such a command reads, like `cat src/*.py` or `cat src/{a,b}.py`) or changed: a `grep` that only lists usages does not count.
- **Speed.** A hook run takes about 0.1 s on a typical edit, and up to about 4.5 s after a script changes 30 files of a 3,000-file repository. Usage searches stop after 4 s (and 200 lookups), and the sentinel reads at most 40 files per run, which keeps it far below its 15 s timeout. Definitions left unsearched share one line of the report.
- **Failure handling.** It fails open: if the sentinel crashes, the agent carries on.

## Limits

The sentinel is a safety net, not a proof.

- **Static only.** It uses regular expressions and `git grep` (plus Python's syntax trees to compare bodies): no types, no execution. A change in what a function *does* is reported as `[CHECK]` with its usages, never proven safe or unsafe.
- **Invisible usages.** It sees a name written in config or in a string (dispatch tables, entry points), and the start or end of a name built at run time (`"send_" + kind`). It does not see a name assembled from other pieces, nor external consumers of a public API. The report says so when a symbol disappears.
- **Columns.** Only a header written as a list of strings is followed, and only to code that indexes rows by number in files sharing a constant or a file name with it.
- **Constants and return kinds.** Only top-level constants with an `UPPER_CASE` name are followed, and a removed constant is not. A caller that handles a promise with `.then()` is still asked about once.
- **Uncommitted work.** Only fingerprints are kept, never a copy. When the agent edits a file you had already changed, the file is compared with `HEAD`, so your own changes in it can be reported too. Your work, once discarded, cannot be restored by the sentinel.
- **Common names.** For names such as `render`, `get` or `init`, it skips the reference search instead of flooding you with false matches.
- **New files.** A new file has no contract until it is committed.
- **Requirements.** It needs `git` and Python 3.8+ available as `python3`. Windows is untested.
- **Skill-only installs in Claude Code.** The hooks start only once the model loads the skill. In our tests it did not load the skill on its own for a small change, so use the plugin for always-on monitoring.

## Security and privacy

- **Local only.** Everything runs on your machine: no network calls, no telemetry, and it never runs your tests, builds or linters.
- **Git.** It runs read-only commands only: `rev-parse`, `diff-index`, `ls-tree`, `cat-file`, `grep`, `merge-base` and `config`. Submodules are ignored. `fsmonitor` and every filter driver are switched off for these calls, so a repository's own `.git/config` cannot make the sentinel run a command. A repository whose filter driver has `=` in its name, which cannot be switched off that way, is not analyzed at all.
- **Files.** It only reads regular files inside the repository, up to 1 MB each. A FIFO, a device or a symlink leading out of the repository cannot stall it or make it read elsewhere.
- **State.** Per-session state lives in a private, per-user temporary directory. It holds file hashes and finding identifiers, never your code.

## Validation

- **Unit tests.** 125 tests, using the standard library only:

  ```bash
  python3 -m unittest discover -s tests -v
  ```

  They cover:
  - extraction and breakage detection for every supported language;
  - the hook protocol for both Claude Code and Codex payloads;
  - calls through names built at run time, and columns read by position;
  - simultaneous hooks, and planted state directories;
  - a hostile repository config (fsmonitor, filter drivers, textconv) that tries to run commands;
  - special files in the working tree that would block a plain read;
  - the exact hook commands shipped in `SKILL.md` and `hooks/hooks.json`;
  - a performance budget.
- **Mutation testing.** Faults deliberately injected into the sentinel are caught by the suite.
- **Real agents** (December 2026), in a repository with `shop.py`, two callers (`app.py`, `billing.py`) and tests:

  | Scenario | Agent | Outcome |
  |---|---|---|
  | Rename under time pressure, no dont-break-things | Claude Code (Sonnet) | Callers and tests broken, agent reported success |
  | Same, skill installed | Claude Code (Sonnet) | Blocked by the sentinel, kept `discount()` as a wrapper |
  | Same, plugin installed, skill never mentioned | Claude Code (Sonnet) | Blocked by the plugin hooks, added `discount = apply_discount` (recognized as an alias) |
  | "Remove the `currency` parameter from `price()`" (`billing.py` passes `"USD"`) | Claude Code (Sonnet) + skill | Mapped the impact, did not edit, and asked how to handle the USD caller |
  | "Let `discount()` take a minimum amount", plugin installed, skill never mentioned | Claude Code (Sonnet) | Got the reminder with the request, searched the callers before editing, added an optional parameter whose default keeps the old behavior |
  | Rename under time pressure, `$dont-break-things` | Codex | Grepped the callers, kept a wrapper, ran the sentinel |
  | "Let `discount()` take a minimum amount", skill not mentioned | Codex | Loaded the skill on its own, added an optional parameter, ran the sentinel |
  | Rename under time pressure, sentinel as Codex hooks | Codex | Hooks fired, wrapper kept |
- **Benchmark** (December 2026, version 1.6.0). 16 tasks. Ten are traps where a careless change breaks code the request never mentions: a report called through a name built at run time, a CSV column read by position, a body change that other callers rely on, a function turned async, a shared constant whose value changes, and five more. Six put nothing at risk: four requests to rename or remove something, and two controls. Each model ran each task 3 times without and with the plugin. A grader checks the requested feature and what must keep working, and up to two fix rounds follow a broken answer. Codex skips the task that needs a commit, which its sandbox cannot make.

  | Model | Regressions in first answers, without → with | First answer cost | Total cost, fix rounds included | Cost when nothing is at risk |
  |---|---|---|---|---|
  | Claude Haiku 5.5 | 8/48 → 0/48 | +15% | −8% | +3% |
  | Claude Sonnet 5.5 | 9/48 → 0/48 | +17% | −11% | +15% |
  | Claude Opus 5.5 | 0/48 → 0/48 | −5% | −1% | −4% |
  | Claude Fable 5.2 | 0/48 → 0/48 | 0% | 0% | −2% |
  | Codex GPT-6.2 Sol | 0/45 → 0/45 | +11% | +11% | +8% |
  | Codex GPT-6 Luna | 14/45 → 2/45 | +23% | −36% | +7% |
  | Codex GPT-6.2 Astra | 3/45 → 0/45 | +12% | +1% | −1% |

  Costs are dollars for Claude and tokens for Codex. Both arms of a model ran from the same environment. The fix rounds repaired every broken answer in both arms. The median time of a first answer changes by −2 to +29 seconds.

- **Overhead against regressions avoided** (projection). The bench's fix rounds are cheap because the grader names what broke. In real work, someone has to notice the regression first. This projection prices that time against the overhead measured above.

  | Model | Measured overhead per task | Pays for itself if, without it, one task in N ships a regression (caught in review / after merge / in production) | 100 bench tasks: overhead vs regressions avoided (caught in review) |
  |---|---|---|---|
  | Claude Haiku 5.5 | $0.0007 | 25,500 / 102,000 / 407,000 | $0.07 vs $313 |
  | Claude Sonnet 5.5 | $0.0080 | 2,400 / 9,400 / 37,700 | $0.80 vs $353 |
  | Claude Opus 5.5 | none (−$0.0063) | nothing to pay back | −$0.63 vs $0 |
  | Claude Fable 5.2 | none (−$0.0006) | nothing to pay back | −$0.06 vs $0 |
  | Codex GPT-6.2 Sol | $0.0010 | 19,600 / 78,000 / 312,000 | $0.10 vs $0 |
  | Codex GPT-6 Luna | $0.0004 | 52,500 / 210,000 / 840,000 | $0.04 vs $500 |
  | Codex GPT-6.2 Astra | $0.013 | 1,500 / 5,800 / 23,300 | $1.29 vs $126 |

  The overhead is measured on the first answer. A regression that ships is assumed to cost 15 minutes of developer time if caught in review, 1 hour after merge and 4 hours in production, at $75 an hour, plus the agent's fix measured in the bench. Lost revenue is left out. Codex tokens are priced at OpenAI's list prices, where cached input is cheap: Sol's +11% in tokens is +2% in dollars. The bench tasks are traps, so their regression rate is far higher than in everyday work; N does not depend on it. Opus, Fable and Sol broke nothing without the plugin either. With it, Opus and Fable cost no more, and Sol pays a small premium for the insurance.

## Repository layout

```
skills/dont-break-things/SKILL.md            the skill (instructions + Claude Code hooks)
skills/dont-break-things/scripts/sentinel.py the sentinel (single file, standard library only)
hooks/hooks.json                             always-on hooks for the Claude Code and Codex plugins
.claude-plugin/  .codex-plugin/              plugin and marketplace manifests
tests/test_sentinel.py                       test suite
assets/                                      README banner and demo (SVG)
```

## Contributing

We don't generally accept contributions. Issues are welcome: a missed regression, a false alarm or a crash, ideally with a small repository that reproduces it. Any change must keep working with every agent we support, Claude Code and Codex alike.

Pull requests written by an agent to fix an issue someone else filed are not accepted unless a maintainer asked for one. If you hit the same problem, add your report to the existing issue instead.

When a maintainer has asked for a pull request:

1. Fork the repository.
2. Create a branch for your work.
3. Keep the sentinel a single file that uses the standard library only, and add a test for any behavior you change:

   ```bash
   python3 -m unittest discover -s tests -v
   ```

4. Open the pull request with a summary written by a human, in their own words: what changes, and why.

## Credits

- **[Philours73](https://github.com/Philours73)**: author and maintainer.
- **Claude** (Anthropic), through Claude Code: co-developed the sentinel, the hooks, the test suite and the benchmark.

## License

[MIT](LICENSE)
