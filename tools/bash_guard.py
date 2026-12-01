"""bash_guard.py - PreToolUse hook for the Bash and PowerShell tools: an ALLOWLIST. Only known-safe commands run; everything else is refused with a reason.

Claude Code runs this before every Bash / PowerShell call (see .claude/settings.json) and sends the call as JSON on stdin.
The command is cut into segments (&& || ; | ( ) newline). EVERY segment's program must be on the allowlist or the whole call is refused (exit 2, one line on stderr).
Allowed: git status/log/diff/show/ls-files/rev-parse/add/commit/push/fetch/branch(list), python/py <file.py> or -m <module>, grep/rg/cat/head/tail/wc/ls/dir/pwd/cd/echo/printf/
sort/uniq/find (no -delete/-exec), docker ps/compose ps|up, ollama list|ps, pip list|show, where/which, read-only sed, a few harmless filters (cut, tr, diff ...).
Short python -c / stdin snippets only when they import nothing risky and write no file outside the temp folder.
Writers (cp mv rm touch mkdir dd tee sed -i, Set-Content ...) run ONLY when every target is in the temp allowlist (/tmp, $TMP/$TEMP, the Claude scratchpad, /dev/null)
and never inside a protected root (CLAUDE_PROJECT_DIR and the main checkout = parent of `git rev-parse --git-common-dir`, so a worktree cannot touch the main repo).
Redirects (> >>) go only to that same temp allowlist. PowerShell calls (--powershell or tool_name PowerShell) use the same guard: Get-*, Select-String, Test-Path, Measure-Object, Write-Output ... only.
Every refusal is appended to .brain/activity.log as "BLOCKED <reason> <command>" through watch.py's own logger.
A bad hook input (not JSON) = allow + log "guard error"; but a command the guard cannot read is REFUSED (fail closed).
Manual check:  echo {"tool_input":{"command":"git checkout -- STATE.md"}} | python tools/bash_guard.py     (exit code 2)
Standard library only.
"""
import ast
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or HERE.parent).resolve()

# ---------------------------------------------------------------- paths
SAFE_VAR = r"(?:\$\{?(?:tmp|temp|tmpdir)\}?|\$env:(?:tmp|temp|tmpdir)|%(?:tmp|temp)%)"
_PROT = None   # cache of protected roots (tests may replace it)


def _norm(p):
    """Forward slashes, and the git-bash drive form /e/x becomes e:/x."""
    p = str(p).replace("\\", "/")
    m = re.match(r"^/([A-Za-z])(?=/|$)", p)
    if m:
        p = m.group(1) + ":/" + p[m.end():].lstrip("/")
    return p


def protected_roots():
    """Lower-case normalised folders nobody may write into: the project folder and the main checkout (matters inside a worktree)."""
    global _PROT
    if _PROT is None:
        roots = [_norm(ROOT).lower().rstrip("/")]
        common = None
        try:
            r = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=str(ROOT), capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                common = Path(r.stdout.strip())
        except Exception:
            pass
        if common is None:                              # git not on PATH: a worktree has a ".git" FILE that says "gitdir: <main>/.git/worktrees/<name>"
            try:
                g = ROOT / ".git"
                if g.is_file():
                    gd = Path(g.read_text(encoding="utf-8", errors="replace").split(":", 1)[1].strip())
                    common = gd.parent.parent
            except Exception:
                pass
        try:
            if common is not None:
                common = common if common.is_absolute() else (ROOT / common)
                common = common.resolve()
                if common.name.lower() == ".git":
                    roots.append(_norm(common.parent).lower().rstrip("/"))
        except Exception:
            pass
        _PROT = roots
    return _PROT


def under_protected(n):
    n = _norm(n).lower()
    return any(n == r or n.startswith(r + "/") for r in protected_roots())


def expand(t, variables):
    """Fill in $NAME / ${NAME} that were assigned earlier in the same command."""
    for _ in range(3):
        new = re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: variables.get(m.group(1) or m.group(2), m.group(0)), t)
        if new == t:
            break
        t = new
    return t


def allowed(t, variables):
    """True if this write target is on the short allowlist (temp folders, /dev/null) and not inside a protected root."""
    t = expand(t, variables).strip()
    low = t.replace("\\", "/").lower()
    if low in ("/dev/null", "nul", "$null", "/dev/stdout", "/dev/stderr", "/dev/tty") or re.fullmatch(r"/dev/fd/\d+", low):
        return True
    if ".." in low.split("/"):
        return False
    m = re.match(SAFE_VAR + r"(/|$)", low)
    if low.startswith("/tmp/") or m:
        rest = low[5:] if low.startswith("/tmp/") else low[m.end():]
        return not re.search(r"[$%`]", rest)               # an unknown $X after the safe prefix could be "../.." : refuse
    n = _norm(t).lower()
    if "/temp/claude/" in n and "/scratchpad" in n:
        return not re.search(r"[$%`]", n) and not under_protected(n)
    tmp = _norm(tempfile.gettempdir()).lower().rstrip("/") + "/"
    return n.startswith(tmp) and not re.search(r"[$%`]", n) and not under_protected(n)


# ---------------------------------------------------------------- reading the command
HEREDOC = re.compile(r"<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")
ARITH = re.compile(r"\$\(\([^()]*\)\)")
Q_TICK, Q_DOLLAR, Q_ESC = "\ue000", "\ue001", "\ue002"   # markers: a backtick / "$" / escaped "$" that is plain text (quoted) and must not start a substitution


def split_heredocs(text):
    """Return (text without heredoc bodies, [(body, quoted)]). An unterminated heredoc is NOT hidden: its lines stay in the text."""
    out, bodies, queue, active, body = [], [], [], None, []
    for ln in text.replace("\r\n", "\n").split("\n"):
        if active is not None:
            if ln.strip() == active[0]:
                bodies.append(("\n".join(body), active[1]))
                active, body = (queue.pop(0) if queue else None), []
            else:
                body.append(ln)
            continue
        out.append(ln)
        queue = [(m.group(2), bool(m.group(1))) for m in HEREDOC.finditer(ln)]
        if queue:
            active = queue.pop(0)
    if active is not None:
        out.extend(body)
    return "\n".join(out), bodies


def paren_end(s, j):
    """Index just after the ')' that closes a '$(' (j = index right after the '$('). Quotes inside are honoured. Unterminated = len(s)."""
    depth, n = 1, len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            k = s.find("'", j + 1)
            j = n if k < 0 else k + 1
            continue
        if c == '"':
            j = dq_end(s, j + 1)
            continue
        depth += (c == "(") - (c == ")")
        j += 1
        if depth == 0:
            return j
    return n


def dq_end(s, j):
    """Index just after the '"' that closes a double-quoted string (j = index right after the opening quote)."""
    n = len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
        elif c == '"':
            return j + 1
        elif s.startswith("$(", j):
            j = paren_end(s, j + 2)
        else:
            j += 1
    return n


def lex(s):
    """Tiny shell reader. Tokens: ('w', text) word, ('op', x) separator, ('redir', op, fd), ('rin',) input redirect."""
    toks, buf, has, i, n = [], [], False, 0, len(s)

    def flush():
        nonlocal buf, has
        if has:
            toks.append(("w", "".join(buf)))
        buf, has = [], False

    while i < n:
        c = s[i]
        if c in " \t\r":
            flush()
            i += 1
        elif c == "\n":
            flush()
            toks.append(("op", ";"))
            i += 1
        elif c == "\\":
            if s[i + 1:i + 2] == "\n":
                i += 2
                continue
            buf.append(s[i:i + 2])
            has = True
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            j = n if j < 0 else j
            buf.append(s[i + 1:j].replace("`", Q_TICK).replace("$(", Q_DOLLAR + "("))
            has = True
            i = j + 1
        elif c == '"':
            j, seg = i + 1, []
            while j < n and s[j] != '"':
                if s.startswith("$(", j):                  # a real $( ... ) inside quotes: keep it whole, with its own quotes
                    e = paren_end(s, j + 2)
                    seg.append(s[j:e])
                    j = e
                elif s[j] == "`":
                    k = s.find("`", j + 1)
                    k = n - 1 if k < 0 else k
                    seg.append(s[j:k + 1])
                    j = k + 1
                elif s[j] == "\\" and j + 1 < n and s[j + 1] in '"\\$`':
                    seg.append({"$": Q_ESC, "`": Q_TICK}.get(s[j + 1], s[j + 1]))
                    j += 2
                else:
                    seg.append(s[j])
                    j += 1
            buf.append("".join(seg))
            has = True
            i = j + 1
        elif c == "#" and not has:
            while i < n and s[i] != "\n":
                i += 1
        elif c in "();`":
            flush()
            toks.append(("op", c))
            i += 1
        elif c == "|":
            flush()
            toks.append(("op", "|"))
            i += 2 if s[i + 1:i + 2] in ("|", "&") else 1
        elif c == "&":
            if s[i + 1:i + 2] == ">":                      # &> and &>>
                flush()
                op = ">>" if s[i + 2:i + 3] == ">" else ">"
                toks.append(("redir", op, None))
                i += 1 + len(op)
            else:
                flush()
                toks.append(("op", "&"))
                i += 2 if s[i + 1:i + 2] == "&" else 1
        elif c == ">":
            if s[i + 1:i + 2] == "(":                      # process substitution >( ... )
                flush()
                toks.append(("op", "("))
                i += 2
                continue
            fd = None
            if has and "".join(buf).isdigit():
                fd, buf, has = "".join(buf), [], False
            else:
                flush()
            op = next(o for o in (">>", ">|", ">&", ">") if s.startswith(o, i))
            toks.append(("redir", op, fd))
            i += len(op)
        elif c == "<":
            if s[i + 1:i + 2] == "(":
                flush()
                toks.append(("op", "("))
                i += 2
                continue
            if has and "".join(buf).isdigit():
                buf, has = [], False
            else:
                flush()
            toks.append(("rin",))
            i += 1
            while s[i:i + 1] in ("<", "-", "&"):
                i += 1
        else:
            buf.append(c)
            has = True
            i += 1
    flush()
    return toks


def segments(toks):
    seg = []
    for t in toks:
        if t[0] == "op":
            if seg:
                yield seg
            seg = []
        else:
            seg.append(t)
    if seg:
        yield seg


def subs_in(w):
    """Inner text of every $( ... ) (balanced) and `...` found in a word."""
    out, i = [], 0
    while i < len(w):
        if w.startswith("$(", i):
            e = paren_end(w, i + 2)
            out.append(w[i + 2:e - 1] if e <= len(w) and w[e - 1:e] == ")" and e > i + 2 else w[i + 2:e])
            i = e
        elif w[i] == "`":
            j = w.find("`", i + 1)
            j = len(w) if j < 0 else j
            out.append(w[i + 1:j])
            i = j + 1
        else:
            i += 1
    return out


# ---------------------------------------------------------------- PowerShell reader
class Refuse(Exception):
    pass


def ps_split(text):
    """Cut PowerShell text into segments [(words, redirect_targets)]. Anything we cannot read safely raises Refuse."""
    segs, words, redirs = [], [], []
    buf, has, pending = [], False, False
    i, n = 0, len(text)

    def flush():
        nonlocal buf, has, pending
        if has:
            w = "".join(buf)
            (redirs if pending else words).append(w)
            pending = False
        buf, has = [], False

    def end():
        nonlocal words, redirs
        flush()
        if words or redirs:
            segs.append((words, redirs))
        words, redirs = [], []

    while i < n:
        c = text[i]
        nx = text[i + 1:i + 2]
        if c in " \t\r":
            flush()
            i += 1
        elif c in "\n;":
            end()
            i += 1
        elif c == "|":
            end()
            i += 2 if nx == "|" else 1
        elif c == "&":
            if nx != "&":
                raise Refuse("the & (run) operator")
            end()
            i += 2
        elif c == "`":
            raise Refuse("a backtick")
        elif c in "{}()":
            raise Refuse("a script block or parentheses")
        elif c == "[":
            raise Refuse("a .NET type or index")
        elif c == "<":
            raise Refuse("an input redirect")
        elif c == "$" and nx == "(":
            raise Refuse("a $( ) sub-command")
        elif c == "#" and not has:
            while i < n and text[i] != "\n":
                i += 1
        elif c == "@" and nx in ("'", '"') and re.match(r"[ \t]*\r?\n", text[i + 2:]):   # here-string
            q = nx
            m = re.compile(r"\r?\n" + q + "@").search(text, i + 2)
            if not m:
                raise Refuse("a here-string that never ends")
            body = re.sub(r"^[ \t]*\r?\n", "", text[i + 2:m.start()], count=1)
            if q == '"' and (re.search(r"\$\(|`", body)):
                raise Refuse("a sub-command inside a here-string")
            buf.append(body)
            has = True
            i = m.end()
        elif c == "@" and nx in ("(", "{"):
            raise Refuse("an @( ) or @{ } block")
        elif c == "'":
            j = i + 1
            seg = []
            while j < n:
                if text[j] == "'":
                    if text[j + 1:j + 2] == "'":
                        seg.append("'")
                        j += 2
                        continue
                    break
                seg.append(text[j])
                j += 1
            buf.append("".join(seg))
            has = True
            i = j + 1
        elif c == '"':
            j = i + 1
            seg = []
            while j < n:
                if text[j] == '"':
                    if text[j + 1:j + 2] == '"':
                        seg.append('"')
                        j += 2
                        continue
                    break
                if text[j] == "`":
                    raise Refuse("a backtick")
                if text[j] == "$" and text[j + 1:j + 2] == "(":
                    raise Refuse("a $( ) sub-command")
                seg.append(text[j])
                j += 1
            buf.append("".join(seg))
            has = True
            i = j + 1
        elif c == ">":
            cur = "".join(buf)
            if has and (cur.isdigit() or cur == "*"):
                buf, has = [], False
            else:
                flush()
            i += 1
            while text[i:i + 1] == ">":
                i += 1
            if text[i:i + 1] == "&" and text[i + 1:i + 2].isdigit():     # 2>&1
                i += 2
            else:
                pending = True
        else:
            buf.append(c)
            has = True
            i += 1
    end()
    return segs


# ---------------------------------------------------------------- helpers for single programs
def option_free(args):
    return [a for a in args if a == "-" or not a.startswith("-")]


def skip_values(args, takes):
    """Words that are not options and not the value of an option listed in `takes`."""
    out, k = [], 0
    while k < len(args):
        a = args[k]
        if a in takes:
            k += 2
        elif a.startswith("-") and a != "-":
            k += 1
        else:
            out.append(a)
            k += 1
    return out


def inplace_files(args):
    """File arguments of sed -i (the script word is not a file)."""
    files, script, k = [], False, 0
    while k < len(args):
        a = args[k]
        if a in ("-e", "-f", "--expression", "--file"):
            script, k = True, k + 2
        elif a.startswith("--"):
            script = script or a.startswith(("--expression=", "--file="))
            k += 1
        elif a.startswith("-") and len(a) > 1:
            if re.fullmatch(r"-[A-Za-z0-9]*[ef]", a):
                script, k = True, k + 2
            else:
                k += 1
        else:
            files.append(a)
            k += 1
    return files if script else files[1:]


def is_inplace(args):
    return any(a.startswith("--in-place") or (not a.startswith("--") and re.match(r"^-[A-Za-z0-9]*i", a)) for a in args)


PS_PATH = {"-path", "-filepath", "-literalpath", "-lp", "-fp", "-destination"}
PS_SWITCH = {"-force", "-append", "-noclobber", "-nonewline", "-passthru", "-whatif", "-confirm", "-notypeinformation",
             "-recurse", "-wait", "-verbose"}


def ps_args(args):
    """(named path values, other named values, positional words) of a PowerShell cmdlet call."""
    paths, named, pos, k = [], {}, [], 0
    while k < len(args):
        a = args[k]
        if re.fullmatch(r"-[A-Za-z]+:?", a) or re.match(r"-[A-Za-z]+:\S", a):
            name, _, val = a.partition(":")
            low = name.lower()
            if val:
                k += 1
            elif low in PS_SWITCH:
                val, k = None, k + 1
            else:
                val, k = (args[k + 1] if k + 1 < len(args) else ""), k + 2
            if val is not None:
                (paths if low in PS_PATH else []).append(val)
                named[low] = val
        else:
            pos.append(a)
            k += 1
    return paths, named, pos


# ---------------------------------------------------------------- the allowlist
SIMPLE = {"cd", "pwd", "echo", "printf", "cat", "head", "tail", "wc", "ls", "dir", "where", "which", "true", "false", ":", "[", "[[", "test",
          "cut", "tr", "diff", "sha256sum", "sha1sum", "md5sum", "basename", "dirname", "date", "nl", "tac", "rev", "comm", "stat", "du", "df",
          "seq", "whoami", "hostname", "uname", "read", "exit", "return", "break", "continue", "column", "grep", "egrep", "fgrep", "findstr", "od", "sleep", "ps"}
PS_OK = {"select-string", "test-path", "measure-object", "write-output", "write-host", "select-object", "sort-object", "where-object",
         "format-table", "format-list", "out-string", "set-location", "select", "ft", "fl"}
PS_WRITERS = {"set-content", "add-content", "out-file", "tee-object", "new-item", "ni", "export-csv", "export-clixml", "clear-content", "sc", "ac"}
PS_COPY = {"copy-item", "cpi", "cp", "copy"}
PS_MOVE = {"move-item", "mi", "mv", "move", "rename-item", "ren", "rni"}
PS_REMOVE = {"remove-item", "ri", "rm", "rmdir", "rd", "del", "erase", "unlink"}
TMP_TIER = {"touch", "mkdir", "dd", "tee", "truncate"} | PS_COPY | PS_MOVE | PS_REMOVE
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}", "fi", "done", "esac"}
LOOPS = {"for", "case", "select"}
SAFE_ENV = {"PYTHONIOENCODING", "PYTHONUTF8", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "LC_ALL", "LANG", "TZ", "NO_COLOR", "CI", "PAGER", "GIT_PAGER"}
BAD_VARS = re.compile(r"^(PATH|IFS|BASH_ENV|ENV|SHELL|LD_\w*|DYLD_\w*|GIT_\w*|PYTHONSTARTUP|PYTHONHOME)$", re.I)
PATH_PROGRAMS = re.compile(r"^(python[\d.]*|py|pythonw|git|pytest|powershell|pwsh)$")

GIT_SUBS = {"status", "log", "diff", "show", "ls-files", "rev-parse", "add", "commit", "push", "fetch", "branch",
            "check-ignore", "cat-file", "rev-list", "ls-tree", "config"}      # the last five only read (config: see git_reason)
GIT_BRANCH_LIST = {"-a", "-r", "-v", "-vv", "-l", "--list", "--show-current", "--all", "--remotes", "--verbose", "--no-color", "--color",
                   "--merged", "--no-merged", "--contains", "--no-contains", "--sort", "--format", "--points-at"}
SAFE_MODS = {"sys", "json", "re", "math", "collections", "itertools", "functools", "hashlib", "datetime", "textwrap", "string", "statistics",
             "pathlib", "os", "csv", "base64", "html", "tempfile", "unicodedata", "difflib", "fnmatch", "glob", "random", "time", "typing", "dataclasses", "enum", "decimal", "fractions"}
OS_SAFE = {"environ", "getenv", "getcwd", "listdir", "path", "sep", "linesep", "name", "stat", "walk", "cpu_count", "scandir", "fspath", "curdir", "pardir", "pathsep"}
BAD_NAMES = {"exec", "eval", "compile", "getattr", "setattr", "delattr", "globals", "locals", "vars", "input", "breakpoint", "__import__"}
BAD_ATTRS = {"system", "popen", "spawn", "fork", "kill", "startfile", "write_text", "write_bytes", "unlink", "rmdir", "touch", "mkdir", "makedirs",
             "rename", "symlink_to", "hardlink_to", "chmod", "chown", "truncate", "modules", "meta_path", "path_hooks", "exec_module", "load_module",
             "removedirs", "rmtree"}
TEMP_CREATOR = re.compile(r"mkdtemp|mktemp|gettempdir")


class Ctx:
    def __init__(self, cwd):
        self.cwd = cwd
        self.vars = {}


def note_temp_variables(text, ctx):
    """X=$(... mktemp / mkdtemp ...) makes X a temp path, so later writes to $X are fine."""
    for m in re.finditer(r"(?<![\w$])([A-Za-z_]\w*)=(\$\(|`)", text):
        if m.group(2) == "`":
            end = text.find("`", m.end())
            inner = text[m.end():end if end >= 0 else len(text)]
        else:
            depth, j = 1, m.end()
            while j < len(text) and depth:
                depth += (text[j] == "(") - (text[j] == ")")
                j += 1
            inner = text[m.end():j]
        if TEMP_CREATOR.search(inner):
            ctx.vars[m.group(1)] = "$TEMP/_"


# ---------------------------------------------------------------- python snippets (python -c / python - <<EOF)
def _open_ok(call, is_name):
    """open(...) is fine to read; to write, its path must be a plain string on the temp allowlist."""
    if any(k.arg is None for k in call.keywords):
        return False
    pos = call.args if is_name else [None] + list(call.args)
    mode = pos[1] if len(pos) > 1 else None
    for k in call.keywords:
        if k.arg == "mode":
            mode = k.value
    if mode is None:
        return True
    if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
        return False
    if not set(mode.value) - set("rbtU"):
        return True
    first = call.args[0] if (is_name and call.args) else None
    return isinstance(first, ast.Constant) and isinstance(first.value, str) and allowed(first.value, {})


def py_code_reason(code):
    """Reason string if this python snippet is not clearly safe, else None."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return "python code the guard cannot read"
    os_ok, called = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            called.add(id(node.func))
        if isinstance(node, ast.Name) and node.id == "open" and not isinstance(node.ctx, ast.Load):
            return "python rebinds open"
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os":
            if node.attr not in OS_SAFE:
                return f"python os.{node.attr}"
            os_ok.add(id(node.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in SAFE_MODS:
                    return f"python imports {a.name}"
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if node.level or top not in SAFE_MODS or top == "os":
                return f"python imports from {node.module}"
        elif isinstance(node, ast.Name):
            if node.id in BAD_NAMES or (node.id.startswith("__") and node.id != "__name__"):
                return f"python name {node.id}"
            if node.id == "open" and id(node) not in called:
                return "python uses open without calling it directly"
            if node.id == "os" and id(node) not in os_ok:
                return "python uses os in a way the guard cannot follow"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr in BAD_ATTRS:
                return f"python attribute {node.attr}"
        elif isinstance(node, ast.Call):
            f = node.func
            fname = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if any(k.arg == "dir" for k in node.keywords) or (fname in ("mkstemp", "mkdtemp", "NamedTemporaryFile", "TemporaryDirectory") and len(node.args) > 2):
                return "python temp file with a chosen folder"
            if isinstance(f, ast.Name) and f.id == "open" and not _open_ok(node, True):
                return "python open() for writing outside the temp folder"
            if isinstance(f, ast.Attribute):
                if f.attr == "open" and not _open_ok(node, False):
                    return "python .open() for writing"
                if f.attr == "replace" and len(node.args) + len(node.keywords) < 2:
                    return "python Path.replace"
    return None


# ---------------------------------------------------------------- per-program rules
def git_reason(args):
    args = list(args)
    while args and (args[0] == "--no-pager" or (args[0] == "-C" and len(args) > 1 and _norm(args[1]).lower().rstrip("/") in (".", _norm(ROOT).lower().rstrip("/")))):
        del args[:2 if args[0] == "-C" else 1]                 # git -C <this project folder> is the same as plain git
    if not args:
        return "git with no command"
    sub, rest = args[0], args[1:]
    if sub.startswith("-"):
        return f"git option {sub} before the command"
    if sub not in GIT_SUBS:
        return f"git {sub} is not on the allowed list"
    if any(a == "--output" or a.startswith("--output=") for a in rest):
        return f"git {sub} --output writes a file"
    if sub == "config":
        reads = [a for a in rest if not a.startswith("-")]
        if any(a in ("--unset", "--unset-all", "--add", "--replace-all", "--edit", "-e", "--rename-section", "--remove-section", "--file", "-f", "--global", "--system") for a in rest) \
                or len(reads) > 1 and not any(a in ("--get", "--get-all", "--get-regexp") for a in rest):
            return "git config can only read"
    if sub == "push":
        bad = next((a for a in rest if a in ("-f", "--force", "--force-with-lease", "--delete", "-d", "--mirror", "--prune") or a.startswith(("--force-with-lease=", "+", ":"))), None)
        if bad:
            return f"git push {bad}"
    if sub == "branch":
        if "--delete" in rest or any(re.match(r"^-[A-Za-z]*[dDmMcCu]", a) for a in rest if not a.startswith("--")):
            return "git branch can only list"
        if any(not a.startswith("-") for a in rest) and not any(a in ("-l", "--list", "--contains", "--merged", "--no-merged", "--points-at") for a in rest):
            return "git branch can only list"
        if any(a.startswith("-") and a.split("=")[0] not in GIT_BRANCH_LIST for a in rest):
            return "git branch can only list"
    return None


def python_reason(args, ctx, bodies, depth, ps):
    if args and args[0] in ("--version", "-V"):
        return None
    k = 0
    while k < len(args):
        a = args[k]
        if re.fullmatch(r"-[A-Za-z]*c", a):
            if k + 1 >= len(args):
                return "python -c with no code"
            return py_code_reason(args[k + 1])
        if re.fullmatch(r"-[A-Za-z]*m", a):
            mod = args[k + 1] if k + 1 < len(args) else ""
            rest = args[k + 2:]
            if not mod:
                return "python -m with no module"
            top = mod.split(".")[0].lower()
            if top in ("venv", "ensurepip", "compileall", "zipapp"):
                return f"python -m {mod} writes files"
            if top in ("pip", "pip3") and not (rest and rest[0] in ("list", "show")):
                return "python -m pip: only list and show are allowed"
            return None
        if a in ("-W", "-X"):
            k += 2
        elif a == "-":
            if not bodies or ps:
                return "python reading code from stdin"
            return next((r for r in (py_code_reason(b) for b, _q in bodies) if r), None)
        elif a.startswith("-"):
            k += 1
        else:
            if not re.search(r"\.pyw?$", a.lower()):
                return f"python runs {a}, which is not a .py file"
            if re.search(r"watch\.py$", a) and args[k + 1:k + 2] == ["run"] and k + 2 < len(args):
                return check_command(args[k + 2], None, ctx, depth + 1)
            return None
    return "python with no script"


def sed_reason(args, v):
    files = inplace_files(args)
    if is_inplace(args):
        bad = next((f for f in files if not allowed(f, v)), None)
        return f"sed -i on {bad}" if bad else None
    if any(a in ("-f", "--file") or a.startswith("--file=") or re.fullmatch(r"-[A-Za-z0-9]*f", a) for a in args):
        return "sed -f (a script file)"
    rest = [a for a in args if not a.startswith("-")]
    for f in files:
        if f in rest:
            rest.remove(f)
    if any(re.search(r"(?<![\w\\])[weW](?!\w)", s) for s in rest):
        return "sed script with a w/e command (writes or runs)"
    return None


def find_reason(args):
    bad = next((a for a in args if a in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls")), None)
    return f"find {bad}" if bad else None


def tmp_reason(name, args, ctx, ps):
    """cp mv rm touch mkdir dd tee truncate and the PowerShell writers: allowed only when every write target is temp."""
    v = ctx.vars
    if name in PS_WRITERS:
        paths, named, pos = ps_args(args)
        target = paths[0] if paths else (pos[0] if pos else None)
        if name in ("new-item", "ni") and named.get("-name"):
            target = (target + "/" if target else "") + named["-name"]
        if target is None:
            return f"{name} with no visible target"
        return None if allowed(target, v) else f"{name} into {target}"
    if name in PS_COPY:
        if ps or name in ("copy-item", "cpi"):
            paths, named, pos = ps_args(args)
            dest = named.get("-destination") or (pos[1] if len(pos) > 1 else None)
        else:
            dest = next((args[k + 1] for k, a in enumerate(args) if a in ("-t", "--target-directory") and k + 1 < len(args)), None)
            if not dest:
                files = option_free(args)
                dest = files[-1] if len(files) > 1 else None
        if not dest:
            return f"{name} with no visible destination"
        return None if allowed(dest, v) else f"{name} into {dest}"
    if name in PS_MOVE or name in PS_REMOVE:
        if ps or "-" in name:
            paths, named, pos = ps_args(args)
            files = paths + pos
        else:
            files = option_free(args)
        if not files:
            return f"{name} with no visible target"
        bad = next((f for f in files if not allowed(f, v)), None)
        return f"{name} on {bad}" if bad else None
    if name == "dd":
        bad = next((a[3:] for a in args if a.startswith("of=") and not allowed(a[3:], v)), None)
        return f"dd into {bad}" if bad else None
    if name == "tee":
        bad = next((f for f in option_free(args) if not allowed(f, v)), None)
        return f"tee into {bad}" if bad else None
    files = skip_values(args, {"-s", "--size", "-r", "--reference", "-t", "-d", "--date", "-m", "--mode"}) if name in ("touch", "truncate") else option_free(args)
    if not files:
        return f"{name} with no visible target"
    bad = next((f for f in files if not allowed(f, v)), None)
    return f"{name} on {bad}" if bad else None


def check_program(name, args, ctx, bodies, depth, ps):
    low = [a.lower() for a in args]
    if ps and (name.startswith("get-") or name in PS_OK):
        return None
    if name in PS_WRITERS:
        return tmp_reason(name, args, ctx, ps)
    if name in SIMPLE:
        return None
    if name in TMP_TIER:
        return tmp_reason(name, args, ctx, ps)
    if name == "git":
        return git_reason(args)
    if re.fullmatch(r"python[\d.]*|py|pythonw", name):
        return python_reason(args, ctx, bodies, depth, ps)
    if name == "pytest":
        return None
    if name == "export":
        bad = next((a for a in args if a.split("=")[0] not in SAFE_ENV or "=" not in a), None)
        return f"export {bad}" if bad else None
    if name == "sed":
        return sed_reason(args, ctx.vars)
    if name == "rg":
        bad = next((a for a in args if a == "--pre" or a.startswith("--pre=") or a.startswith("--hostname-bin")), None)
        return f"rg {bad} runs a program" if bad else None
    if name == "sort":
        bad = next((a for a in args if a == "--output" or a.startswith(("--output=", "--compress-program")) or re.fullmatch(r"-[A-Za-z]*o[A-Za-z]*", a)), None)
        return f"sort {bad} writes a file" if bad else None
    if name == "uniq":
        return "uniq with an output file" if len(option_free(args)) > 1 else None
    if name == "find":
        return find_reason(args)
    if name == "docker" or name == "docker-compose":
        words = [a for a in args]
        if name == "docker":
            if not words or words[0].startswith("-"):
                return "docker option before the command"
            if words[0] == "ps":
                return None
            if words[0] != "compose":
                return f"docker {words[0]} is not on the allowed list"
            words = words[1:]
        sub = next((w for w in skip_values(words, {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"})), None)
        return None if sub in ("ps", "up") else f"docker compose {sub} is not on the allowed list"
    if name == "ollama":
        return None if args and args[0] in ("list", "ps") else "ollama: only list and ps are allowed"
    if name in ("pip", "pip3"):
        return None if args and args[0] in ("list", "show") else "pip: only list and show are allowed"
    if name in ("powershell", "pwsh"):
        for k, a in enumerate(low):
            if a in ("-command", "-c", "-cmd") and k + 1 < len(args):
                return check_command(" ".join(args[k + 1:]), None, ctx, depth + 1, ps=True)
            if a in ("-encodedcommand", "-e", "-ec") and k + 1 < len(args):
                try:
                    import base64
                    return check_command(base64.b64decode(args[k + 1]).decode("utf-16-le"), None, ctx, depth + 1, ps=True)
                except Exception:
                    return "an encoded PowerShell command"
        return "powershell without -Command"
    return f"{name} is not on the allowed list"


def check_simple(words, redirs, ctx, bodies, depth, ps):
    """One simple command: words = program + arguments, redirs = [(op, target)]."""
    for op, tgt in redirs:
        if not allowed(tgt, ctx.vars):
            return f"a redirect ({op}) into {tgt}"
    if not ps:
        env = []
        while words and (words[0] in KEYWORDS or re.match(r"^[A-Za-z_]\w*=", words[0])):
            w = words.pop(0)
            if w in ("done", "fi", "esac", "}"):           # closers: whatever follows is a redirect target, not a program
                return None
            if w in KEYWORDS:
                continue
            name, _, val = w.partition("=")                # NAME=value before the command
            env.append(name)
            if not val.endswith("$"):                      # X=$(...): note_temp_variables already decided what X is
                ctx.vars[name] = expand(val, ctx.vars)
        bad = next((n for n in env if BAD_VARS.match(n)), None)
        if bad:
            return f"setting {bad}"
        if not words or words[0] in LOOPS:
            return None
        bad = next((n for n in env if n not in SAFE_ENV), None)    # NAME=value in front of a real command
        if bad:
            return f"setting {bad} for one command"
    if not words:
        return None
    prog = words[0]
    if re.search(r"[\\/]", prog):
        n = _norm(prog)
        if not (re.match(r"^[A-Za-z]:/", n) or n.startswith("/")):
            return f"{prog}: a program run by path must have a full path"
    name = re.split(r"[\\/]", prog)[-1].lower()
    name = re.sub(r"\.(exe|cmd|bat)$", "", name)
    if re.search(r"[\\/]", prog) and not PATH_PROGRAMS.match(name):
        return f"{prog}: only python, git, pytest and powershell may be run by path"
    return check_program(name, words[1:], ctx, bodies, depth, ps)


def check_segment(seg, ctx, bodies, depth):
    words, redirs, k = [], [], 0
    while k < len(seg):
        t = seg[k]
        if t[0] == "w":
            words.append(t[1])
        elif t[0] == "redir":
            tgt = seg[k + 1][1] if k + 1 < len(seg) and seg[k + 1][0] == "w" else ""
            k += 1
            if tgt and not (t[1] == ">&" and re.fullmatch(r"\d+-?|-", tgt)):
                redirs.append((t[1], tgt))
                for inner in subs_in(tgt):
                    why = check_command(inner, None, ctx, depth + 1)
                    if why:
                        return why
        elif t[0] == "rin":
            k += 1
        k += 1
    for w in words:                                    # $(...) and `...` hidden inside quotes
        for inner in subs_in(w):
            why = check_command(inner, None, ctx, depth + 1)
            if why:
                return why
    return check_simple(words, redirs, ctx, bodies, depth, False)


def check_ps(cmd, ctx, depth):
    try:
        segs = ps_split(cmd.replace("\r\n", "\n"))
    except Refuse as e:
        return f"PowerShell text with {e}"
    for words, redirs in segs:
        why = check_simple(list(words), [(">", r) for r in redirs], ctx, [], depth, True)
        if why:
            return why
    return None


def check_command(cmd, cwd=None, ctx=None, depth=0, ps=False):
    """Return a short reason if `cmd` is not on the allowlist (or writes outside it), else None. A command it cannot read is refused."""
    try:
        if depth > 5:
            return "commands nested too deep to check"
        ctx = ctx or Ctx(cwd or ROOT)
        if ps:
            return check_ps(cmd, ctx, depth)
        text, bodies = split_heredocs(ARITH.sub("0", cmd))
        note_temp_variables(text, ctx)
        for body, quoted in bodies:                    # an unquoted heredoc body is expanded by the shell: its $( ) really run
            if not quoted:
                for inner in subs_in(body):
                    why = check_command(inner, None, ctx, depth + 1)
                    if why:
                        return why
        for seg in segments(lex(text)):
            why = check_segment(seg, ctx, bodies, depth)
            if why:
                return why
        return None
    except Exception as e:
        return f"the guard could not read this command ({type(e).__name__})"


# ---------------------------------------------------------------- hook entry
def _log(line):
    """Append to .brain/activity.log through watch.py's own logger. Never raises."""
    try:
        sys.path.insert(0, str(HERE))
        import watch
        watch._append_log(line)
    except Exception:
        pass


def one_line(cmd):
    return re.sub(r"[ \t]+", " ", re.sub(r"\s*\n\s*", " \u23ce ", cmd.replace("\r", "").strip()))[:4000]


def main(stdin_text=None, log=None, argv=None):
    log = log or _log
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace") if stdin_text is None else stdin_text
        d = json.loads(raw or "{}")
        cmd = (d.get("tool_input") or {}).get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return 0
        ps = "--powershell" in (sys.argv[1:] if argv is None else argv) or d.get("tool_name") == "PowerShell"
        why = check_command(cmd, d.get("cwd") or ROOT, ps=ps)
    except Exception as e:                             # bad hook input: allow, and say so
        try:
            log(f"guard error: {type(e).__name__}: {e}"[:300])
        except Exception:
            pass
        return 0
    if not why:
        return 0
    try:
        log(f"BLOCKED {why} {one_line(cmd)}")
    except Exception:
        pass
    msg = f"BLOCKED by bash guard: {why}. Only allowlisted commands run here; to change a file use the Edit/Write tools."
    sys.stderr.write(msg.encode("ascii", "replace").decode("ascii") + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
