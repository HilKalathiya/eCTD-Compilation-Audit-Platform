"""bash_guard.py - PreToolUse hook: refuses a Bash command that writes a file in the repo by any route except the Edit/Write tools.

Claude Code runs this before every Bash call (see .claude/settings.json) and sends the call as JSON on stdin.
Default = ALLOW. It answers exit 2 (= refuse, one line on stderr) only when it sees a write whose target is not on the
SHORT ALLOWLIST: /dev/null, NUL, /tmp/*, $TMP/$TEMP paths, the Claude scratchpad, and fd copies (2>&1, >&2).
Write routes it knows: > >> 1> &> redirects, sed/perl -i, tee, cp/mv/rm/dd/truncate/touch on repo paths,
python -c / python - that open a file for writing, and PowerShell Set-Content/Add-Content/Out-File/New-Item.
Every refusal is appended to .brain/activity.log as "BLOCKED <reason> <command>" through watch.py's own logger.
It must never crash: bad JSON or any internal error = allow the call and log "guard error".
Manual check:  echo {"tool_input":{"command":"echo x >> STATE.md"}} | python tools/bash_guard.py     (exit code 2)
Standard library only.
"""
import json
import os
import posixpath
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or HERE.parent).resolve()

# ---------------------------------------------------------------- paths
SAFE_VAR = r"(?:\$\{?(?:tmp|temp|tmpdir)\}?|\$env:(?:tmp|temp|tmpdir)|%(?:tmp|temp)%)"


def _norm(p):
    """Forward slashes, and the git-bash drive form /e/x becomes e:/x."""
    p = str(p).replace("\\", "/")
    m = re.match(r"^/([A-Za-z])(?=/|$)", p)
    if m:
        p = m.group(1) + ":/" + p[m.end():].lstrip("/")
    return p


def expand(t, variables):
    """Fill in $NAME / ${NAME} that were assigned earlier in the same command."""
    for _ in range(3):
        new = re.sub(r"\$\{(\w+)\}|\$(\w+)", lambda m: variables.get(m.group(1) or m.group(2), m.group(0)), t)
        if new == t:
            break
        t = new
    return t


def allowed(t, variables):
    """True if this write target is on the short allowlist."""
    t = expand(t, variables).strip()
    low = t.replace("\\", "/").lower()
    if low in ("/dev/null", "nul", "$null", "/dev/stdout", "/dev/stderr", "/dev/tty") or re.fullmatch(r"/dev/fd/\d+", low):
        return True
    if ".." in low.split("/"):
        return False
    if low.startswith("/tmp/") or re.match(SAFE_VAR + r"(/|$)", low):
        return True
    n = _norm(t).lower()
    if "/temp/claude/" in n and "/scratchpad" in n:
        return True
    tmp = _norm(tempfile.gettempdir()).lower().rstrip("/") + "/"
    return n.startswith(tmp) and not re.search(r"[$%`]", n)


def in_repo(t, cwd, variables):
    """True if this path is (or may be, because a variable is not known) inside the repo."""
    t = expand(t, variables).strip()
    if allowed(t, {}):
        return False
    if re.search(r"[$%`]", t):
        return True
    if t.startswith("~"):
        return False
    n = _norm(t)
    if not (re.match(r"^[A-Za-z]:/", n) or n.startswith("/")):
        n = posixpath.join(_norm(cwd), n)
    n = posixpath.normpath(n).lower()
    r = _norm(ROOT).lower().rstrip("/")
    return n == r or n.startswith(r + "/")


# ---------------------------------------------------------------- reading the command
HEREDOC = re.compile(r"<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")


def split_heredocs(text):
    """Return (text without heredoc bodies, [bodies]). An unterminated heredoc is NOT hidden: its lines stay in the text."""
    out, bodies, queue, active, body = [], [], [], None, []
    for ln in text.replace("\r\n", "\n").split("\n"):
        if active is not None:
            if ln.strip() == active:
                bodies.append("\n".join(body))
                active, body = (queue.pop(0) if queue else None), []
            else:
                body.append(ln)
            continue
        out.append(ln)
        queue = [m.group(2) for m in HEREDOC.finditer(ln)]
        if queue:
            active = queue.pop(0)
    if active is not None:
        out.extend(body)
    return "\n".join(out), bodies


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
            buf.append(s[i + 1:j])
            has = True
            i = j + 1
        elif c == '"':
            j, seg = i + 1, []
            while j < n and s[j] != '"':
                if s[j] == "\\" and j + 1 < n and s[j + 1] in '"\\$`':
                    seg.append(s[j + 1])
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


# ---------------------------------------------------------------- what counts as a write
MODE = r"""['"][rbtU]*[wxa+][rbtUwxa+]*['"]"""
# a word that shows the code or command works in a temp folder (then a write through a variable is not a repo write)
TEMP_SRC = re.compile(r"mkdtemp|mktemp|tempfile|gettempdir|\$\{?(?:TMP|TEMP|TMPDIR)\b|\$env:(?:TEMP|TMP)|%(?:TEMP|TMP)%|/tmp/|scratchpad|/Temp/"
                      r"|environ\[.(?:TEMP|TMP)", re.I)
DIRECT_TARGETS = [r"\bopen\s*\(\s*[rbfu]{0,2}(['\"])(.+?)\1\s*,\s*(?:mode\s*=\s*)?" + MODE,
                  r"\bPath\s*\(\s*[rbfu]{0,2}(['\"])(.+?)\1\s*\)\s*\.(?:write_text|write_bytes|unlink|touch|rmdir)\b"]
PY_WRITES = [
    r"\bopen\s*\((?:[^()\n]|\([^()\n]*\))*?,\s*(?:mode\s*=\s*)?" + MODE,
    r"\bmode\s*=\s*" + MODE,
    r"\.write_(?:text|bytes)\s*\(",
    r"\bshutil\.(?:copy\w*|move|rmtree)\s*\(",
    r"\bos\.(?:remove|unlink|rename|replace|rmdir|removedirs)\s*\(",
    r"\.(?:unlink|touch|rmdir)\s*\(",
]
PS_FILE_API = re.compile(r"\[(?:system\.)?io\.file\]::(?:writeall\w+|appendall\w+|appendtext|createtext|create|delete|copy|move|replace|openwrite)\b", re.I)


def python_writes(code, anchored=False):
    """Reason string if this python code writes a file outside the allowlist, else None.
    A target written as a plain string is judged by that string. A target held in a variable cannot be seen,
    so it passes only when the code or its arguments show a temp folder (anchored)."""
    hit = next((p for p in PY_WRITES if re.search(p, code, re.S)), None)
    if not hit:
        return None
    why = "python code that writes a file"
    direct = [m.group(2) for p in DIRECT_TARGETS for m in re.finditer(p, code, re.S)]
    if direct:
        return None if all(allowed(p, {}) for p in direct) else why
    if anchored or TEMP_SRC.search(code):
        return None
    paths = [m.group(2) for m in re.finditer(r"""(['"])((?:\\.|(?!\1).)*)\1""", code)
             if "/" in m.group(2) or "\\" in m.group(2) or re.search(r"\.[A-Za-z0-9]{1,5}$", m.group(2))]
    return None if paths and all(allowed(p, {}) for p in paths) else why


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
    """File arguments of sed/perl -i (the script word is not a file)."""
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


WRITERS = {"set-content", "add-content", "out-file", "tee-object", "new-item", "ni", "export-csv", "export-clixml",
           "clear-content", "sc", "ac"}
PS_COPY = {"copy-item", "cpi", "cp", "copy"}
PS_MOVE = {"move-item", "mi", "mv", "move", "rename-item", "ren", "rni"}
PS_REMOVE = {"remove-item", "ri", "rm", "rmdir", "rd", "del", "erase", "unlink"}
WRAPPERS = {"sudo", "command", "builtin", "time", "nohup", "exec", "nice", "env", "stdbuf", "timeout"}
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}", "fi", "done", "esac"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}


class Ctx:
    def __init__(self, cwd):
        self.cwd = cwd
        self.vars = {}


def note_temp_variables(text, ctx):
    """X=$(... mkdtemp ...) and  for d in $(cat <scratchpad file>)  make X / d a temp path, so later writes to $X are fine."""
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
        if TEMP_SRC.search(inner):
            ctx.vars[m.group(1)] = "$TEMP/_"
    for m in re.finditer(r"\bfor\s+(\w+)\s+in\s+(.*?)[;\n]\s*do\b", text, re.S):
        if TEMP_SRC.search(m.group(2)):
            ctx.vars[m.group(1)] = "$TEMP/_"


def check_command(cmd, cwd=None, ctx=None, depth=0):
    """Return a short reason if `cmd` writes a file by a forbidden route, else None."""
    if depth > 5:
        return None
    ctx = ctx or Ctx(cwd or ROOT)
    text, bodies = split_heredocs(cmd)
    if PS_FILE_API.search(text):
        return "a .NET file write"
    note_temp_variables(text, ctx)
    for seg in segments(lex(text)):
        why = check_segment(seg, ctx, bodies, depth)
        if why:
            return why
    return None


def check_segment(seg, ctx, bodies, depth):
    words, k = [], 0
    while k < len(seg):
        t = seg[k]
        if t[0] == "w":
            words.append(t[1])
        elif t[0] == "redir":
            tgt = seg[k + 1][1] if k + 1 < len(seg) and seg[k + 1][0] == "w" else ""
            k += 1
            if tgt and not (t[1] == ">&" and re.fullmatch(r"\d+-?|-", tgt)) and not allowed(tgt, ctx.vars):
                return f"a redirect ({t[1]}) into {tgt}"
        elif t[0] == "rin":
            k += 1
        k += 1
    for w in words:                                    # $(...) and `...` hidden inside quotes
        for m in re.finditer(r"\$\(([^()]*)\)|`([^`]*)`", w):
            why = check_command(m.group(1) or m.group(2), None, ctx, depth + 1)
            if why:
                return why
    while words and re.match(r"^[A-Za-z_]\w*=", words[0]):     # NAME=value before the command
        name, _, val = words.pop(0).partition("=")
        if not val.endswith("$"):                      # X=$(...): note_temp_variables already decided what X is
            ctx.vars[name] = expand(val, ctx.vars)
    while words and (words[0] in KEYWORDS or words[0].lower() in WRAPPERS):
        w = words.pop(0).lower()
        if w in WRAPPERS:
            while words and (words[0].startswith("-") or re.match(r"^[A-Za-z_]\w*=", words[0]) or words[0].isdigit()):
                words.pop(0)
    if not words:
        return None
    name = re.split(r"[\\/]", words[0])[-1].lower()
    name = re.sub(r"\.(exe|cmd|bat)$", "", name)
    return check_command_words(name, words[1:], ctx, bodies, depth)


def check_command_words(name, args, ctx, bodies, depth):
    low = [a.lower() for a in args]
    cwd, v = ctx.cwd, ctx.vars
    sub = lambda s: check_command(s, None, ctx, depth + 1)

    if name in SHELLS:
        for k, a in enumerate(args):
            if re.fullmatch(r"-[a-z]*c", a):
                return sub(args[k + 1]) if k + 1 < len(args) else None
        if not option_free(args):                      # script comes from stdin (heredoc)
            return next((w for w in map(sub, bodies) if w), None)
        return None
    if name == "eval":
        return sub(" ".join(args))
    if name == "cmd":
        for k, a in enumerate(low):
            if a in ("/c", "/k"):
                return sub(" ".join(args[k + 1:]))
        return None
    if name in ("powershell", "pwsh"):
        for k, a in enumerate(low):
            if a in ("-command", "-c", "-cmd"):
                return sub(" ".join(args[k + 1:]))
            if a in ("-encodedcommand", "-e", "-ec") and k + 1 < len(args):
                try:
                    import base64
                    return sub(base64.b64decode(args[k + 1]).decode("utf-16-le"))
                except Exception:
                    return "an encoded PowerShell command"
        return None
    if re.fullmatch(r"python[\d.]*|py|pythonw", name):
        k = 0
        anchored = any(allowed(a, v) for a in args if not a.startswith("-"))   # e.g. python - "$TEMP/x" or python -c code "$S/out"
        while k < len(args):
            a = args[k]
            if a == "-c":
                return python_writes(args[k + 1], anchored) if k + 1 < len(args) else None
            if a in ("-W", "-X"):
                k += 2
            elif a == "-":
                break
            elif a.startswith("-"):
                k += 1
            else:
                if re.search(r"watch\.py$", a) and args[k + 1:k + 2] == ["run"] and k + 2 < len(args):
                    return sub(args[k + 2])
                return None                            # python script.py / -m module: not a write route we can see
        return next((w for w in (python_writes(b, anchored) for b in bodies) if w), None)
    if name in ("sed", "perl") and is_inplace(args):
        bad = next((f for f in inplace_files(args) if not allowed(f, v)), None)
        return f"{name} -i on {bad}" if bad else None
    if name == "tee":
        bad = next((f for f in option_free(args) if not allowed(f, v)), None)
        return f"tee into {bad}" if bad else None
    if name in PS_COPY or name in ("install", "ln"):
        dest = next((args[k + 1] for k, a in enumerate(low) if a in ("-t", "--target-directory", "-destination") and k + 1 < len(args)), None)
        if not dest:
            files = option_free(args)
            dest = files[-1] if len(files) > 1 else None
        return f"{name} into {dest}" if dest and in_repo(dest, cwd, v) else None
    if name in PS_MOVE or name in PS_REMOVE:           # a move also takes the file away from where it was
        bad = next((f for f in option_free(args) if in_repo(f, cwd, v)), None)
        return f"{name} on {bad}" if bad else None
    if name == "dd":
        bad = next((a[3:] for a in args if a.startswith("of=") and in_repo(a[3:], cwd, v)), None)
        return f"dd into {bad}" if bad else None
    if name in ("truncate", "touch"):
        bad = next((f for f in skip_values(args, {"-s", "--size", "-r", "--reference", "-t", "-d", "--date"}) if in_repo(f, cwd, v)), None)
        return f"{name} on {bad}" if bad else None
    if name in WRITERS:
        paths, named, pos = ps_args(args)
        target = paths[0] if paths else (pos[0] if pos else None)
        if name in ("new-item", "ni"):
            if str(named.get("-itemtype", "file")).lower().startswith(("d", "j", "s")):
                return None                            # a folder is not a file
            if named.get("-name"):
                target = (target + "/" if target else "") + named["-name"]
        if target is None:
            return f"{name} with no visible target"
        return None if allowed(target, v) else f"{name} into {target}"
    return None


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


def main(stdin_text=None, log=None):
    log = log or _log
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace") if stdin_text is None else stdin_text
        d = json.loads(raw or "{}")
        cmd = (d.get("tool_input") or {}).get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            return 0
        why = check_command(cmd, d.get("cwd") or ROOT)
    except Exception as e:                             # a guard must never break the work: allow, and say so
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
    msg = f"BLOCKED by bash guard: {why}. Shell file writes are not allowed here; use the Edit/Write tools."
    sys.stderr.write(msg.encode("ascii", "replace").decode("ascii") + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
