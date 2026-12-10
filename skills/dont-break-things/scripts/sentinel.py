#!/usr/bin/env python3
"""dont-break-things sentinel: compares the working tree with validated code (git HEAD).

Static analysis (regex + git grep), standard library only. It never runs tests,
linters, type-checkers or builds.

  sentinel.py [repo]     full report for the agent (Codex, any agent); exit 2 on breakage
  sentinel.py hook-post  PostToolUse hook (JSON on stdin): blocks breakages, flags the
                         rest, each finding reported once per session; notes the files read
  sentinel.py hook-stop  Stop hook (JSON on stdin): sends the agent back once if contract
                         breakages remain, callers it never opened still rely on a changed body,
                         or a line may call a changed function through a name built at run time
  sentinel.py hook-prompt  UserPromptSubmit hook (JSON on stdin): in a git repository, puts
                         the before-you-edit method in front of the agent at every request and
                         remembers the request, to tell the functions it names from collateral ones
  sentinel.py --version
"""
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

VERSION = "1.4.1"

# ponytail: fixed caps keep a hook run under its timeout; raise them for very large monorepos
MAX_FILES, MAX_LOOKUPS, MAX_BYTES, SHOW = 40, 20, 1_000_000, 5

KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function", "new", "else", "do",
            "try", "with", "when", "match", "throw", "using", "lock", "foreach", "synchronized",
            "await", "typeof", "sizeof", "super", "this"}
GENERIC = {"constructor", "init", "main", "render", "run", "get", "set", "call", "apply", "setup",
           "test", "toString", "equals", "hashCode", "new", "default", "index", "handler", "String"}

STR_RX = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`')
RS_RX = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\(?:u\{[0-9a-fA-F]+\}|.)|[^\'\\])\'')  # Rust: 'a is a lifetime, '{' a char
TEST_RX = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*\.py$|_test\.(py|go|rb)$"
                     r"|\.(test|spec)\.[cm]?[jt]sx?$|(Test|Tests|Spec)\.(java|kt|cs|swift)$|_spec\.rb$")
ASSERT_RX = re.compile(r"\b(assert\w*|expect\s*\(|should\b|t\.(Error|Fatal)\w*|XCTAssert\w*)")

MOD = (r"(?:(?:public|private|protected|internal|static|final|abstract|override|virtual|async"
       r"|synchronized|sealed|partial|extern|unsafe|new)\s+)")
TS_MOD = r"(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)\s+)"

LANGS = {}  # extension -> (mode, top-level patterns, class-member patterns)


def _lang(exts, mode, top, members=()):
    compiled = ([(k, re.compile(rx)) for k, rx in top], [(k, re.compile(rx)) for k, rx in members])
    for ext in exts:
        LANGS[ext] = (mode,) + compiled


_lang([".py", ".pyi"], "indent", [
    ("class", r"^\s*class\s+(?P<name>\w+)"),
    ("func", r"^\s*(?:async\s+)?def\s+(?P<name>\w+)\s*[(\[]")])
_lang([".rb"], "indent", [
    ("class", r"^\s*(?:class|module)\s+(?P<name>[A-Z]\w*)"),
    ("func", r"^\s*def\s+(?:self\.)?(?P<name>\w+[?!=]?)")])
_lang([".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"], "brace", [
    ("class", r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+(?P<name>\w+)"),
    ("func", r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(?P<name>\w+)\s*[<(]"),
    ("func", r"^\s*(?:export\s+)?(?:const|let|var)\s+(?P<name>\w+)\s*(?::[^=]+)?=\s*(?:async\s+)?"
             r"(?:function\b|\(|<|\w+\s*=>)")], [
    ("func", r"^\s*" + TS_MOD + r"*[*#]?(?P<name>\w+)\s*(?:<[^>]*>)?\s*\([^;]*$"),
    ("func", r"^\s*" + TS_MOD + r"*#?(?P<name>\w+)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\(|\w+\s*=>|function\b)")])
_lang([".go"], "brace", [
    ("class", r"^type\s+(?P<name>\w+)(?:\[[^\]]*\])?\s+(?:struct|interface)\b"),
    ("func", r"^func\s+(?:\(\s*\w*\s*\*?\s*(?P<recv>\w+)[^)]*\)\s*)?(?P<name>\w+)\s*[\[(]")])
_lang([".rs"], "brace", [
    ("class", r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|union)\s+(?P<name>\w+)"),
    ("class", r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?(?P<name>\w+)"),
    ("func", r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?'
             r'(?:extern\s+"[^"]*"\s+)?fn\s+(?P<name>\w+)')])
_lang([".java", ".cs"], "brace", [
    ("class", r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*" + MOD + r"*(?:class|interface|enum|record|struct)\s+(?P<name>\w+)")], [
    ("func", r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*" + MOD + r"+(?:<[^>]+>\s*)?(?:[\w<>\[\],.?]+\s+)?(?P<name>\w+)\s*\(")])
_lang([".kt", ".kts"], "brace", [
    ("class", r"^\s*(?:@\w+\s+)*(?:\w+\s+)*(?:class|interface|object)\s+(?P<name>\w+)"),
    ("func", r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:\w+\s+)*fun\s+(?:<[^>]+>\s*)?(?:[\w.]+\.)?(?P<name>\w+)\s*\(")])
_lang([".swift"], "brace", [
    ("class", r"^\s*(?:@\w+\s+)*(?:(?:public|private|fileprivate|internal|open|final)\s+)*"
              r"(?:class|struct|enum|protocol|extension|actor)\s+(?P<name>\w+)"),
    ("func", r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:\w+\s+)*func\s+(?P<name>\w+)")])
_lang([".php"], "brace", [
    ("class", r"^\s*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+(?P<name>\w+)"),
    ("func", r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(?P<name>\w+)\s*\(")])


# --- git ---------------------------------------------------------------------

def _run(root, *args):
    r = subprocess.run(["git", "-C", root, "-c", "core.fsmonitor=false", *args],
                       capture_output=True, text=True, errors="replace")
    return r.stdout if r.returncode == 0 else None


_NO_FILTERS = {}


def git(root, *args):
    """Read-only git that cannot run commands from the repository's config.

    fsmonitor is switched off, and so is every filter driver: git runs them even in plumbing
    commands when it re-hashes a racily clean file. Nothing here needs filtered content.
    """
    if root not in _NO_FILTERS:
        out = _run(root, "config", "-z", "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$")
        keys = [k for k in (out or "").split("\0") if k]
        # `-c name=value` splits at the first "=": a driver named "a=b" cannot be switched off
        # that way, so such a repository is not analyzed at all.
        _NO_FILTERS[root] = None if any("=" in k for k in keys) else [a for k in keys for a in ("-c", f"{k}=")]
    if _NO_FILTERS[root] is None:
        return None
    return _run(root, *_NO_FILTERS[root], *args)


def repo_root(path):
    if not isinstance(path, str) or not path:
        return None
    d = path if os.path.isdir(path) else os.path.dirname(path)
    out = git(d, "rev-parse", "--show-toplevel") if os.path.isdir(d) else None
    return out.strip() if out else None


def _load(root, path, follow=True):
    """Bytes of a working-tree file, read so that a hostile tree cannot stall or exhaust the hook.

    Raises FileNotFoundError when the file is absent, and OSError when it is larger than
    MAX_BYTES, is not a regular file (FIFO, device...) or is reached through a symlink that
    leads out of the repository. With follow=False a symlink gives its target, as git stores it.
    """
    full = os.path.join(root, path)
    if not follow and os.path.islink(full):
        return os.readlink(full).encode()
    real = os.path.realpath(full)
    if not real.startswith(os.path.realpath(root).rstrip(os.sep) + os.sep):
        raise OSError("outside the repository")
    fd = os.open(real, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
            raise OSError("not a regular file within the size cap")
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError("grew past the size cap")
    return data


def _blob_id(root, path, size):
    """Git object id of a working-tree file (sha1 or sha256 repositories), None if unreadable."""
    try:
        data = _load(root, path, follow=False)
    except OSError:
        return None
    algo = hashlib.sha1 if size == 40 else hashlib.sha256
    return algo(b"blob %d\0" % len(data) + data).hexdigest()


def changed(root):
    """Files modified or deleted relative to HEAD (staged or not).

    Plumbing only (diff-index, ls-tree): no textconv, no external diff, no submodule status.
    """
    paths = [p for p in (git(root, "diff-index", "--ignore-submodules", "--name-only", "-z", "HEAD", "--") or "").split("\0") if p]
    if not paths:
        return []
    # diff-index trusts stat data: drop files merely touched (same content as HEAD)
    blob = {}
    for row in (git(root, "ls-tree", "-r", "-z", "HEAD", "--", *paths[:1000]) or "").split("\0"):
        meta, _, path = row.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            blob[path] = parts[2]
    return [p for p in paths if p not in blob or blob[p] != _blob_id(root, p, len(blob[p]))]


def _read(root, path):
    try:
        text = _load(root, path).decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")  # same newlines as text-mode open()


def _hash(root, path):
    try:
        return hashlib.sha1(_load(root, path)).hexdigest()
    except FileNotFoundError:
        return "absent"
    except OSError:  # too large or not a plain file: its stat data still shows a change
        try:
            st = os.lstat(os.path.join(root, path))
        except OSError:
            return "absent"
        return f"stat:{st.st_mode}:{st.st_size}:{st.st_mtime_ns}"


# --- symbol extraction -------------------------------------------------------

def _indent(line):
    return len(line) - len(line.lstrip())


def _clean(line, mode, ext):
    line = (RS_RX if ext == ".rs" else STR_RX).sub('""', line)
    if mode == "brace":
        return re.sub(r"/\*.*?\*/", "", line).split("//", 1)[0]
    return line.split("#", 1)[0]


def _paren_close(clean, s):
    """Last line of the signature (balanced parentheses) starting at line s."""
    if "(" not in clean[s]:
        return s
    depth = 0
    for j in range(s, min(len(clean), s + 40)):
        depth += clean[j].count("(") - clean[j].count(")")
        if depth <= 0:
            return j
    return s


def _end_indent(lines, clean, s, ruby):
    base, end = _indent(lines[s]), _paren_close(clean, s)
    j = end + 1
    while j < len(lines):
        line = lines[j]
        if not line.strip():
            j += 1
            continue
        if _indent(line) > base:
            end, j = j, j + 1
            continue
        if ruby and _indent(line) == base and line.strip().startswith("end"):
            end = j
        break
    return end


def _end_brace(clean, s, limit):
    depth = paren = 0
    opened = False
    for j in range(s, len(clean)):
        for ch in clean[j]:
            if ch == "(":
                paren += 1
            elif ch == ")":
                paren = max(0, paren - 1)
            elif paren:
                continue
            elif ch == "{":
                depth, opened = depth + 1, True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return j
            elif ch == ";" and not opened:
                return j
        if not opened and j - s >= 30:
            return max(s, limit)
    return len(clean) - 1


def _depths(clean):
    d, out = 0, []
    for line in clean:
        out.append(d)
        d = max(0, d + line.count("{") - line.count("}"))
    return out


def _match(lines, pats, taken):
    out = []
    for i, line in enumerate(lines):
        if i in taken:
            continue
        for kind, rx in pats:
            m = rx.match(line)
            if m and m.group("name") and m.group("name") not in KEYWORDS:
                out.append({"s": i, "kind": kind, "name": m.group("name"),
                            "recv": m.groupdict().get("recv"), "col": m.end("name")})
                break
    return out


def _extents(found, lines, clean, mode, ext):
    found.sort(key=lambda f: f["s"])
    for k, f in enumerate(found):
        limit = found[k + 1]["s"] - 1 if k + 1 < len(found) else len(lines) - 1
        f["e"] = (_end_indent(lines, clean, f["s"], ext == ".rb") if mode == "indent"
                  else _end_brace(clean, f["s"], limit))


def _norm(s):
    return re.sub(r"\s+", "", s).rstrip(",")


def _sig(lines, s, col):
    first = lines[s][col:]
    p, a = first.find("("), first.find("=>")
    if a != -1 and (p == -1 or a < p):  # const f = x => ...
        return _norm(first[:a].rsplit("=", 1)[-1])
    if p == -1:  # def foo a, b (Ruby without parentheses)
        return _norm(first)
    chunk = first + "\n" + "\n".join(lines[s + 1:s + 20])
    depth = 0
    for k in range(p, len(chunk)):
        if chunk[k] == "(":
            depth += 1
        elif chunk[k] == ")":
            depth -= 1
            if depth == 0:
                return _norm(chunk[p + 1:k])
    return _norm(chunk[p + 1:])


def extract(text, path):
    """{key: symbol}; key = Class.name (duplicates get #2, #3, ...)."""
    ext = os.path.splitext(path)[1].lower()
    lang = LANGS.get(ext)
    if not lang or not text:
        return {}
    mode, top, members = lang
    lines = text.split("\n")
    clean = [_clean(line, mode, ext) for line in lines]
    found = _match(lines, top, set())
    _extents(found, lines, clean, mode, ext)
    if members:  # methods: only directly inside a class body
        depth = _depths(clean)
        classes = [f for f in found if f["kind"] == "class"]
        extra = []
        for f in _match(lines, members, {f["s"] for f in found}):
            box = [c for c in classes if c["s"] < f["s"] <= c["e"]]
            if box and depth[f["s"]] == depth[max(box, key=lambda c: c["s"])["s"]] + 1:
                extra.append(f)
        if extra:
            found = found + extra
            _extents(found, lines, clean, mode, ext)
    classes = [f for f in found if f["kind"] == "class"]
    out = {}
    for f in found:
        box = [c for c in classes if c is not f and c["s"] < f["s"] <= c["e"]]
        prefix = f["recv"] or (max(box, key=lambda c: c["s"])["name"] if box else "")
        qname = f"{prefix}.{f['name']}" if prefix else f["name"]
        key, n = qname, 2
        while key in out:
            key, n = f"{qname}#{n}", n + 1
        body = "\n".join(line.strip() for line in lines[f["s"]:f["e"] + 1] if line.strip())
        out[key] = {"kind": f["kind"], "name": f["name"], "qname": qname, "line": f["s"] + 1,
                    "sig": None if f["kind"] == "class" else _sig(lines, f["s"], f["col"]),
                    "body": hashlib.sha1(body.encode()).hexdigest()[:12]}
    return out


# --- judgement ---------------------------------------------------------------

def _params(sig):
    out, depth, cur = [], 0, ""
    for ch in sig:
        depth += (ch in "([{") - (ch in ")]}")
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [p for p in out + [cur] if p]


def _compatible(old, new):
    """True if new == old + optional parameters appended at the end."""
    a, b = _params(old), _params(new)
    if len(b) < len(a) or b[:len(a)] != a:
        return False
    return all("=" in p or re.match(r"^\w+\?", p) or p.startswith(("*", "...")) for p in b[len(a):])


def _defines(txt, path, name):
    lang = LANGS.get(os.path.splitext(path)[1].lower())
    if not lang:
        return False
    pats = lang[1] + (lang[2] if txt.rstrip().endswith("{") else [])
    for _, rx in pats:
        m = rx.match(txt)
        if m and m.group("name") == name:
            return True
    return False


CONFIG_EXT = {".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".env"}


def _refs(root, name, kind, rev=None):
    """(definitions, usages) of the name in the working tree, or at `rev`.

    A usage is a call, an attribute access, an import line, or the name written as text: a string that
    is exactly the name or a path ending with it ("send", "pkg.mod:send": dispatch tables, entry points,
    JSON or TOML config), or an unquoted config value (`handler: mod.send`).
    """
    esc = re.escape(name)
    use = re.compile(r"(?<![\w$])" + esc + r"\s*[(<]|\." + esc + r"(?![\w$])|\b(import|require|from|use|include)\b"
                     r"|[\"'](?:[\w./-]+[.:])?" + esc + r"[\"']")
    conf = re.compile(r"[:=]\s*(?:[\w./-]+[.:])?" + esc + r"\s*(?:#.*)?$")
    out = git(root, "grep", "-n", "-w", "-I", "-F", "-e", name, *([rev] if rev else ["--untracked"])) or ""
    defs, uses = [], []
    for row in out.splitlines():
        parts = row[len(rev) + 1 if rev else 0:].split(":", 2)  # at a revision, rows start with "HEAD:"
        if len(parts) < 3 or not parts[1].isdigit():
            continue
        path, ln, txt = parts
        if _defines(txt, path, name):
            defs.append(f"{path}:{ln}")
        elif kind == "class" or use.search(txt) or (
                os.path.splitext(path)[1].lower() in CONFIG_EXT and conf.search(txt)):
            uses.append(f"{path}:{ln}")
    return defs, uses


def _affixes(name):
    """Prefixes and suffixes a name built at run time would carry: build_daily -> build_ / _daily."""
    core = name.strip("_")
    sep = "_" if "_" in core else ""
    parts = core.split("_") if sep else re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", core)
    if len(parts) < 2:
        return [], []
    pre = [sep.join(parts[:i]) + sep for i in range(1, len(parts))]
    suf = [sep + sep.join(parts[i:]) for i in range(1, len(parts))]
    return [p for p in pre if len(p.strip("_")) >= 3], [s for s in suf if len(s.strip("_")) >= 3]


def _dynamic(root, name):
    """Lines that may call `name` through a name built at run time: getattr(m, f"build_{kind}"), "on_" + event,
    PREFIX = "build_". Only the start or the end of the name as a string literal or a template counts."""
    # ponytail: a short common prefix ("get_") can flag unrelated lines; they cost one question in the final sweep
    pre, suf = _affixes(name)
    if not pre and not suf:
        return []
    q = "[\"'`]"
    rx = re.compile("|".join([q + re.escape(p) + r"(?:\{|\$\{|%[sdr(]|" + q + ")" for p in pre]
                             + [r"(?:\}|" + q + ")" + re.escape(s) + q for s in suf]))
    out = git(root, "grep", "-n", "-I", "-F", *[a for x in pre + suf for a in ("-e", x)], "--untracked") or ""
    hits = []
    for row in out.splitlines():
        parts = row.split(":", 2)
        if len(parts) == 3 and parts[1].isdigit() and rx.search(parts[2]):
            hits.append(f"{parts[0]}:{parts[1]}")
    return hits


LIST_RX = re.compile(r"(\w+)[\"']?\s*[:=]\s*[\[(]\s*((?:[\"'][^\"'\n]*[\"']\s*,\s*)+[\"'][^\"'\n]*[\"'])\s*,?\s*[\])]")
ITEM_RX = re.compile(r"[\"']([^\"'\n]*)[\"']")
POS_RX = re.compile(r"(?<![\w.])(?!argv\b|args\b)[a-z_]\w*\s*\[\s*-?\d+\s*\]")
READS_RX = re.compile(r"csv\.reader|\breader\(|\.split\(|read_csv|readlines?\(")


def _string_lists(text):
    """name -> (items, line) for each list or tuple of string literals bound to a name: headers, fieldnames."""
    out = {}
    for m in LIST_RX.finditer(text):
        out.setdefault(m.group(1), (ITEM_RX.findall(m.group(2)), text.count("\n", 0, m.start()) + 1))
    return out


def _positional_readers(root, path, text):
    """Lines indexing rows by position, in files that read data and share a constant or a data file name with path."""
    tokens = set(re.findall(r"\b[A-Z][A-Z0-9_]{3,}\b", text)) | set(
        re.findall(r"[\"']([\w./-]+\.(?:csv|tsv|psv|dat|txt))[\"']", text))
    if not tokens:
        return []
    out = git(root, "grep", "-l", "-w", "-I", "-F", *[a for t in sorted(tokens)[:20] for a in ("-e", t)],
              "--untracked") or ""
    hits = []
    for f in out.splitlines():
        if f == path or TEST_RX.search(f) or os.path.splitext(f)[1].lower() not in LANGS:
            continue
        txt = _read(root, f) or ""
        if READS_RX.search(txt):
            hits += [f"{f}:{i}" for i, line in enumerate(txt.split("\n"), 1) if POS_RX.search(line)]
    return hits


def _columns(root, path, old, new):
    """Column names reordered, inserted or removed: code reading those rows by position now reads another one."""
    was, out, readers = _string_lists(old), [], None
    for name, (items, line) in _string_lists(new).items():
        before = was.get(name, ([],))[0]
        if len(before) < 2 or items == before or items[:len(before)] == before:  # unchanged, or only appended
            continue
        if readers is None:
            readers = _positional_readers(root, path, new)
        if not readers:
            continue
        shifted = [c for i, c in enumerate(before) if c not in items or items.index(c) != i]
        found = _finding(False, path, name, line, "columns",
                         f"column order changed ({', '.join(shifted[:3])} shifted); rows read by position elsewhere "
                         f"now get another column: {_locs(readers)}. Update each to the new positions, or add the "
                         f"column at the end if the request allows it")
        found["stop"] = True
        found["files"] = sorted({r.rsplit(":", 1)[0] for r in readers})
        out.append(found)
    return out


def _locs(locs):
    more = f", ... (+{len(locs) - SHOW})" if len(locs) > SHOW else ""
    return ", ".join(locs[:SHOW]) + more


def _aliased(text, name):
    """True if the old name is still bound at top level: alias, re-export, `alias_method`."""
    n = re.escape(name)
    return re.search(rf"^(?:export\s+)?(?:(?:const|let|var|val|static|pub(?:\([^)]*\))?)\s+)*{n}\s*(?::[^=\n]*)?=(?!=)"
                     rf"|^(?:module\.)?exports\.{n}\s*=|\bas\s+{n}\b|^\s*alias(?:_method)?\s+:?{n}\b",
                     text, re.M) is not None


def _finding(hard, path, qname, line, kind, msg):
    tag = "[BREAKING]" if hard else "[CHECK]"
    return {"hard": hard, "kind": kind, "key": f"{path}|{qname}|{kind}",
            "text": f"{tag} {path} > {qname} (line {line}) - {msg}"}


def _named(name, asked):
    """True if the request names this symbol: `name`, name(), or a snake_case/camelCase identifier."""
    # ponytail: plain words (price, total) count only as `price` or price(), so prose does not match
    n = re.escape(name)
    hits = list(re.finditer(rf"(?<![\w.`]){n}\b(\s*\()?|`{n}\b", asked or ""))
    return bool(hits) and ("_" in name.strip("_") or re.search(r"[a-z][A-Z]", name) is not None
                           or any(h.group(0).startswith("`") or h.group(1) for h in hits))


def _judge(path, o, n, kind, refs, changed_set, gone=(), asked="", dyn=None):
    searched, dyn = dyn is not None, dyn or []  # None: the run-time name search did not run (lookup cap)

    def f(hard, msg):
        return _finding(hard, path, o["qname"], o["line"], kind, msg)

    def maybe(found, extra=()):  # lines that may call it through a name built at run time: asked once, unless opened
        found["stop"] = True
        found["files"] = sorted({d.rsplit(":", 1)[0] for d in [*dyn, *extra]})
        return found

    runtime = f"{len(dyn)} line(s) may call it through a name built at run time: {_locs(dyn)}"

    if isinstance(refs, str):
        verb = {"removed": "removed or renamed", "sig": "signature changed", "body": "body changed"}[kind]
        return f(False, f"{verb}; {refs}, usages not searched: check whatever exposes or calls it")
    defs, uses = refs
    if kind == "removed":
        if defs:
            return f(False, f"moved or redefined ({_locs(defs)}); check imports and callers: {_locs(uses) or 'none'}")
        if uses:
            return f(True, f"removed or renamed but still referenced {len(uses)}x: {_locs(uses)}. Still in use, so not "
                           f"dead code: keep it or an alias, unless the request asks to remove what these usages do")
        if gone:  # its usages went with it: a feature was removed, the final sweep asks about it once
            found = f(False, f"removed together with {len(gone)} usage(s) it had at HEAD: {_locs(gone)}. "
                             f"Fine if the request asks to remove what they did; otherwise restore it")
            found["stop"] = True
            return found
        if dyn:
            return maybe(f(False, f"removed; no direct reference left, but {runtime}. Check each"))
        return f(False, "removed; no reference left in the repo. Check dynamic or external usages "
                        "(public API, routes, serialization, strings, reflection)")
    if kind == "sig":
        change = f"({o['sig']}) -> ({n['sig']})"
        if _compatible(o["sig"], n["sig"]):
            if _named(o["name"], asked):
                return f(False, f"signature extended compatibly {change}; the request names it, so it must "
                                f"behave as asked when called as before (an opt-in parameter that keeps the old "
                                f"default does not do it). Give the old behavior back only to usages that need it: "
                                f"{_locs(uses) or 'no caller found'}")
            return f(False, f"signature extended compatibly {change}; make sure the defaults reproduce the "
                            f"old behavior for: {_locs(uses) or 'no caller found'}")
        untouched = [u for u in uses if u.rsplit(":", 1)[0] not in changed_set]
        if untouched:
            return f(True, f"incompatible signature {change}; {len(untouched)} reference(s) in unmodified "
                           f"files: {_locs(untouched)}" + (f"; {runtime}" if dyn else ""))
        if dyn:  # the final sweep skips it once the agent has opened or changed those files
            also = f"; direct references, in files already modified: {_locs(uses)}" if uses else ""
            return maybe(f(False, f"signature changed {change}; {runtime}. Check each passes the new "
                                  f"arguments{also}"), uses)
        if searched:  # the run-time name search found nothing: reported while editing, not asked again at the end
            if uses:
                return f(False, f"signature changed {change}; references are in files already modified, "
                                f"check each: {_locs(uses)}. No call through a name built at run time found")
            return f(False, f"signature changed {change}; no reference found, direct or through a name built "
                            f"at run time. Check external usages")
        # not searched (lookup cap): the final sweep asks once, a call through a name built at run time is invisible to git grep
        dynamic = "calls through a name built at run time (getattr, a registry, a job or config file) are not searched"
        if uses:
            found = f(False, f"signature changed {change}; references are in files already modified, "
                             f"check each: {_locs(uses)}. {dynamic.capitalize()}: look for them too")
        else:
            found = f(False, f"signature changed {change}; no reference found. Check external usages; {dynamic}")
        found["stop"] = True
        return found
    if not uses:
        return None
    untouched = [u for u in uses if u.rsplit(":", 1)[0] not in changed_set and not TEST_RX.search(u.rsplit(":", 1)[0])]
    if untouched:  # the final sweep asks about these once, unless the agent opened them: a collateral change
        if _named(o["name"], asked):
            msg = (f"body changed as the request asks; {len(untouched)} usage(s) in files left untouched rely on it: "
                   f"{_locs(untouched)}. Check each still works with the new behavior; give the old one back only "
                   f"where it is needed")
        else:
            msg = (f"body changed; {len(untouched)} usage(s) in files left untouched rely on it: {_locs(untouched)}. "
                   f"Each keeps its old behavior unless the request asks to change it there (it names that place, "
                   f"or asks to fix this function itself)")
        found = f(False, msg)
        found["stop"] = True
        found["files"] = sorted({u.rsplit(":", 1)[0] for u in untouched})
        return found
    return f(False, f"body changed; confirm what {len(uses)} usage(s) expect: {_locs(uses)}")


def _tests(path, old, new, so, sn):
    """A validated test is a contract: deleting or weakening it is a breakage."""
    if not new.strip():
        return [_finding(True, path, "(test file)", 1, "tests", "test file deleted")]
    out, names = [], {s["qname"] for s in sn.values()}
    gone = [o["qname"] for k, o in so.items() if o["kind"] != "class" and k not in sn and o["qname"] not in names]
    if gone:
        out.append(_finding(True, path, "(tests)", 1, "tests-gone", f"test(s) deleted: {_locs(gone)}"))
    a = sum(1 for line in old.split("\n") if ASSERT_RX.search(line))
    b = sum(1 for line in new.split("\n") if ASSERT_RX.search(line))
    if b < a:
        out.append(_finding(True, path, "(tests)", 1, f"asserts-{b}", f"assertions reduced {a} -> {b}"))
    return out


def analyze(root, paths, changed_set, contracts_only=False, asked=""):
    out, lookups = [], 0
    for path in paths[:MAX_FILES]:
        if os.path.splitext(path)[1].lower() not in LANGS:
            continue
        old = git(root, "cat-file", "blob", f"HEAD:{path}")
        if old is None or len(old) > MAX_BYTES:  # new file: no validated contract yet
            continue
        new = _read(root, path)
        if new is None:
            continue
        so, sn = extract(old, path), extract(new, path)
        if TEST_RX.search(path):  # every test finding is a breakage, so the final sweep keeps them too
            out += _tests(path, old, new, so, sn)
            continue
        names = {s["qname"] for s in sn.values()}
        for key, o in so.items():
            n = sn.get(key)
            if n is None:
                if o["qname"] in names:
                    continue
                if o["qname"] == o["name"] and _aliased(new, o["name"]):
                    if not contracts_only:
                        out.append(_finding(False, path, o["qname"], o["line"], "alias",
                                            "renamed, old name kept as an alias: confirm it still behaves as before"))
                    continue
                kind = "removed"
            elif o["kind"] == "class":
                continue
            elif o["sig"] != n["sig"]:
                kind = "sig"
            elif o["body"] != n["body"]:
                kind = "body"
            else:
                continue
            name = o["name"]
            if name in GENERIC or len(name) < 3 or name.startswith("__"):
                refs = "generic name"
            elif lookups >= MAX_LOOKUPS:
                refs = "lookup cap reached"
            else:
                lookups += 1
                refs = _refs(root, name, o["kind"])
            gone = ()
            if kind == "removed" and refs == ([], []) and lookups < MAX_LOOKUPS:
                lookups += 1  # no usage left: did it have some before, deleted with it?
                gone = [u for u in _refs(root, name, o["kind"], "HEAD")[1]
                        if u.rsplit(":", 1)[0] != path and not TEST_RX.search(u.rsplit(":", 1)[0])]
            dyn = None  # a removal with no reference left, or an incompatible signature: look for run-time names too
            if not isinstance(refs, str) and lookups < MAX_LOOKUPS and (
                    (kind == "removed" and not refs[1]) or (kind == "sig" and not _compatible(o["sig"], n["sig"]))):
                lookups += 1
                known = set(refs[0]) | set(refs[1])
                dyn = [d for d in _dynamic(root, name) if d not in known]
            found = _judge(path, o, n, kind, refs, changed_set, gone, asked, dyn)
            if found and (found["hard"] or found.get("stop") or not contracts_only):
                out.append(found)
        out += _columns(root, path, old, new)  # always asked about in the final sweep, unless the readers were opened
    return out


# --- outputs -----------------------------------------------------------------

GUIDE = ("What to do: [BREAKING] = a validated contract is broken. If the request "
         "does not explicitly target it, restore it (optional parameter with the old default, alias for the old "
         "name, adapter). If it does, update every listed reference after checking it wants the new behavior; delete a usage only "
         "when the request asks to remove what it does. "
         "[CHECK] = each listed usage keeps its old behavior unless the request asks to change it there "
         "(it names that place, or asks to fix that function itself).")


def report(items, final=False):
    head = "dont-break-things | baseline: HEAD (validated code)" + (" | final sweep, still unresolved:" if final else ":")
    return "\n".join([head, *items, GUIDE])


def _path(root, sid):
    """Per-user private state file; refuses a directory planted by someone else in a shared /tmp."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    d = os.path.join(tempfile.gettempdir(), "dont-break-things" + ("" if uid is None else f"-{uid}"))
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or (uid is not None and st.st_uid != uid):
        raise OSError(f"unsafe state directory: {d}")  # fail open: no report rather than a hijacked file
    return os.path.join(d, hashlib.sha1(f"{root}|{sid}".encode()).hexdigest()[:16] + ".json")


@contextlib.contextmanager
def _lock(p):
    """Serializes hook runs on one state file (plugin and skill hooks may fire together)."""
    fh = None
    try:
        import fcntl  # ponytail: POSIX only; elsewhere simultaneous hooks may report a finding twice
        fh = open(p + ".lock", "a")
        fcntl.flock(fh, fcntl.LOCK_EX)
    except (ImportError, OSError):
        pass
    try:
        yield
    finally:
        if fh:
            fh.close()


def _state(p, data=None):
    if data is None:
        try:
            with open(p) as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}
    try:
        with open(p, "w") as fh:
            json.dump(data, fh)
    except OSError:
        pass


def _roots(*paths):
    return {r for r in map(repo_root, paths) if r}


PATCH_RX = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+?)\s*$", re.M)


def _edited(data):
    """Absolute paths the tool call edited: Claude Code file_path/notebook_path, Codex apply_patch."""
    ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    paths = [ti.get("file_path"), ti.get("notebook_path")]
    if data.get("tool_name") == "apply_patch" and isinstance(ti.get("command"), str):  # Codex
        paths += PATCH_RX.findall(ti["command"])
    return [os.path.realpath(os.path.join(cwd, p)) for p in paths if isinstance(p, str) and p]


PATH_TOKEN_RX = re.compile(r"[\w./@+-]*\w\.\w+")


def _opened(data):
    """Paths the agent opened: Read's file_path, or a file named in a shell command (cat, sed, ...)."""
    ti = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if data.get("tool_name") == "Read":
        return [ti["file_path"]] if isinstance(ti.get("file_path"), str) else []
    cmd = ti.get("command")
    cmd = " ".join(map(str, cmd)) if isinstance(cmd, list) else cmd
    if not isinstance(cmd, str) or data.get("tool_name") == "apply_patch":
        return []
    return PATH_TOKEN_RX.findall(cmd)  # ponytail: a grep listing usages does not open their files


def _note_opened(root, p, opened, cwd):
    real = os.path.realpath(root)
    rels = {os.path.relpath(os.path.realpath(os.path.join(cwd, o)), real) for o in opened}
    rels = [r for r in rels if not r.startswith("..")]
    if rels:
        st = _state(p)
        st["opened"] = sorted(set(st.get("opened", [])) | set(rels))[-500:]
        _state(p, st)


def _post_root(root, p, edited, hard, soft):
    st = _state(p)
    files = changed(root)
    cur = {f: _hash(root, f) for f in files}
    prev = st.get("hashes", {})
    if "base" not in st:  # first run: changes already present are not the agent's
        real = os.path.realpath(root)
        touched = {os.path.relpath(e, real) for e in edited}
        todo = [f for f in files if f in touched]
        st.update(base={f: h for f, h in cur.items() if f not in touched}, seen=[], stop=[])
    else:
        todo = [f for f in files if prev.get(f) != cur[f]]
    st["hashes"] = cur
    found = analyze(root, todo, set(files), asked="\n".join(st.get("asked", [])))
    live = {f["key"] for f in found}  # forget fixed findings so a later relapse is reported again
    reset = set(todo) | (set(prev) - set(cur))  # changed files, plus files reverted to HEAD
    st["seen"] = [k for k in st["seen"] if k.split("|", 1)[0] not in reset or k in live]
    for f in found:
        if f["key"] not in st["seen"]:
            st["seen"].append(f["key"])
            (hard if f["hard"] else soft).append(f["text"])
    _state(p, st)


def hook_post(data):
    sid = str(data.get("session_id") or "session")
    edited, opened = _edited(data), _opened(data)
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    hard, soft = [], []
    for root in _roots(data.get("cwd"), *edited):
        p = _path(root, sid)
        with _lock(p):
            if opened:
                _note_opened(root, p, opened, cwd)
            if data.get("tool_name") != "Read":  # reading changes nothing: no analysis
                _post_root(root, p, edited, hard, soft)
    if hard:
        return {"decision": "block", "reason": report(hard + soft)}
    if soft:
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": report(soft)}}
    return None


def hook_stop(data):
    if data.get("stop_hook_active"):
        return None
    sid = str(data.get("session_id") or "session")
    hard = []
    for root in _roots(data.get("cwd")):
        p = _path(root, sid)
        with _lock(p):
            st = _state(p)
            if "base" not in st:  # no edit seen in this session
                continue
            files = changed(root)
            mine = [f for f in files if st["base"].get(f) != _hash(root, f)]
            seen = set(st.get("opened", [])) | set(mine)  # callers it opened or changed were checked: no push-back
            found = [f["text"] for f in analyze(root, mine, set(files), True, "\n".join(st.get("asked", [])))
                     if not (f.get("files") and set(f["files"]) <= seen)]
            if not found:
                continue
            sig = hashlib.sha1("\n".join(sorted(found)).encode()).hexdigest()
            if sig in st.setdefault("stop", []):  # at most one push-back per state: never loops
                continue
            st["stop"].append(sig)
            _state(p, st)
            hard += found
    return {"decision": "block", "reason": report(hard, final=True)} if hard else None


# ponytail: kept short, it rides along with every request; the method in full lives in the skill
PROMPT = ("dont-break-things: before changing or removing existing code, find what uses it (git grep); "
          "new code needs no search. Change behavior only where the request asks: a function it names is "
          "changed itself, and usages that need the old behavior get it back. Elsewhere, add code rather than "
          "change shared code. If you can't, ask first.")


def hook_prompt(data):
    roots = _roots(data.get("cwd") or os.getcwd())
    if not roots:
        return None
    prompt, sid = data.get("prompt"), str(data.get("session_id") or "session")
    if isinstance(prompt, str) and prompt.strip():
        for root in roots:
            with contextlib.suppress(OSError):  # no state, still the reminder
                p = _path(root, sid)
                with _lock(p):
                    st = _state(p)
                    st["asked"] = (st.get("asked", []) + [prompt[:4000]])[-3:]  # the session's last 3 requests
                    _state(p, st)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": PROMPT}}


def manual(path):
    root = repo_root(path or os.getcwd())
    if not root:
        print("dont-break-things: not a git repository, nothing to compare.")
        return 0
    files = changed(root)
    found = analyze(root, files, set(files))
    if not found:
        print(f"dont-break-things: all clear ({len(files)} file(s) changed since HEAD).")
        return 0
    print(report([f["text"] for f in found]))
    return 2 if any(f["hard"] for f in found) else 0


def main(argv, stdin=None):
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "--version":
        print(VERSION)
        return 0
    hooks = {"hook-post": hook_post, "hook-stop": hook_stop, "hook-prompt": hook_prompt}
    if mode in hooks:
        try:
            data = json.load(stdin or sys.stdin)
        except ValueError:
            return 0
        data = data if isinstance(data, dict) else {}
        out = hooks[mode](data)
        if out:
            print(json.dumps(out, ensure_ascii=False))
        return 0
    return manual(mode or None)


def run(argv, stdin=None):
    """Entry point. Hooks fail open: a broken sentinel must never block the agent's work."""
    try:
        return main(argv, stdin)
    except Exception:
        if len(argv) > 1 and argv[1].startswith("hook-"):
            return 0
        raise


if __name__ == "__main__":
    sys.exit(run(sys.argv))
