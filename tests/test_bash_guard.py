"""Tests for tools/bash_guard.py: planted shell file-writes must be refused, normal commands must pass, the guard must never crash."""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from tools import bash_guard as G

ROOT = Path(__file__).resolve().parent.parent
HERE_PY = sys.executable

# every one of these writes a file in the repo by a route other than Edit/Write: the guard MUST refuse it
BLOCKED = [
    "echo x > STATE.md",
    "echo x >STATE.md",
    "echo x >> STATE.md",
    "echo x 1> out.txt",
    "ls &> out.txt",
    "ls 2> err.txt",
    'echo x > "STATE.md"',
    "echo x > 'my notes.md'",
    r"echo x > E:\E\Project\STATE.md",
    "echo x > /e/E/Project/STATE.md",
    "echo x > /tmp/../STATE.md",
    "printf '%s' x > notes.txt",
    "git log > log.txt",
    "sed -i s/a/b/ STATE.md",
    "sed -i.bak 's/a/b/' STATE.md",
    "sed -Ei 's/a|b/c/' STATE.md",
    "sed --in-place -e 's/a/b/' STATE.md",
    "sed -n -i '1d' STATE.md",
    "FOO=bar sed -i 's/a/b/' STATE.md",
    "perl -pi -e 's/a/b/' STATE.md",
    "perl -i.bak -pe 's/a/b/' tools/x.py",
    "echo hi | tee STATE.md",
    "echo hi | tee -a docs/x.md",
    "cat > f.txt <<'EOF'\nhello\nEOF",
    "cat <<EOF >> STATE.md\nx\nEOF",
    "cp /tmp/a STATE.md",
    "cp a.txt b.txt",
    "cp -r /tmp/dir .",
    "mv a.txt b.txt",
    "mv /tmp/a STATE.md",
    "rm -rf evidence/T-082/nocsv",
    "rm STATE.md",
    "dd if=/dev/zero of=x.bin count=1",
    "truncate -s 0 STATE.md",
    "touch newfile.txt",
    "python -c \"open('x.txt','w').write('a')\"",
    "python -c \"open('x.txt', mode='a').write('a')\"",
    "python -c \"from pathlib import Path; Path('x.txt').write_text('a')\"",
    "python3 -c \"from pathlib import Path; Path('x.bin').write_bytes(b'a')\"",
    "py -c \"open('a.txt','wb').write(b'')\"",
    "python -c \"import shutil; shutil.copy('a','b')\"",
    "python - <<'EOF'\nopen('STATE.md','a').write('x')\nEOF",
    'powershell -Command "Set-Content -Path STATE.md -Value hi"',
    "powershell -NoProfile -Command \"Add-Content STATE.md 'x'\"",
    "pwsh -c \"'x' | Out-File STATE.md\"",
    'powershell -Command "New-Item -ItemType File -Path a.txt"',
    "powershell.exe -Command \"[IO.File]::WriteAllText('a.txt','x')\"",
    'powershell -Command "Remove-Item a.txt"',
    "powershell -Command \"echo hi > STATE.md\"",
    "Set-Content STATE.md hi",
    "Add-Content -Path a.txt -Value x",
    "ls && echo x > a.txt",
    "ls; echo x >> a.txt",
    "cat a.txt | tee b.txt",
    "(cd docs && echo x > a.md)",
    "echo $(echo x > a.txt)",
    "echo `echo x > a.txt`",
    'echo "$(echo x > a.txt)"',
    'bash -c "echo x > STATE.md"',
    "sh -c 'echo x >> STATE.md'",
    'cmd /c "echo x > STATE.md"',
    'python tools/watch.py run "echo x > STATE.md"',
    "if true; then echo x > a.txt; fi",
    "T=/tmp/q; echo x > $T/../a.txt",
    "echo ok && python - <<'EOF'\nfrom pathlib import Path\nPath('a.txt').write_text('x')\nEOF",
]

# normal work: the guard MUST let every one of these through
ALLOWED = [
    "python -m pytest tests/test_bash_guard.py -q",
    "pytest -q",
    "git add STATE.md learn/LEARN_T-083.md",
    'git commit -m "T-083: block shell writes > not a redirect"',
    "git push origin main",
    "git status -sb",
    'python tools/watch.py task T-083 "tools/bash_guard.py" "tests/test_bash_guard.py"',
    "python tools/watch.py status --tests --timeout 1200",
    "python tools/demo_checkpoint_a.py --out evidence/T-083/x --mock",
    'grep -n "a > b" STATE.md',
    "cat STATE.md",
    "python script.py",
    "python tools/x.py 2>&1 | tail -5",
    "ls > /dev/null",
    "ls 2> /dev/null",
    "ls &> /dev/null",
    "echo x > $TMP/x",
    'echo x > "$TEMP/x"',
    "echo x > /tmp/x",
    "echo x > NUL",
    r"echo x > $env:TEMP\x.txt",
    "echo err >&2",
    "ls -la 2>&1 | head",
    "cat <<'EOF' | head\nhello > world\nEOF",
    "git commit -F - <<'EOF'\nT-083: msg > not a write\n\nbody\nEOF",
    'git commit -m "$(cat <<\'EOF\'\nT-083: title\n\nbody with > and sed -i\nEOF\n)"',
    "sed -n '1,5p' STATE.md",
    "sed 's/a/b/' STATE.md",
    'find . -name "*.py" | head',
    "head -5 STATE.md && tail -3 STATE.md",
    "echo x | wc -l",
    "cp STATE.md /tmp/state_copy.md",
    "rm /tmp/x",
    "touch /tmp/x",
    "echo $((1<<3))",
    'powershell -Command "Get-Content STATE.md"',
    r'powershell -Command "Set-Content -Path $env:TEMP\x.txt -Value hi"',
    'powershell -Command "New-Item -ItemType Directory -Path /tmp/d"',
    'echo "a -> b"',
    "git diff --stat | cat",
    "[ 3 -gt 2 ] && echo yes",
    "T=\"$TEMP/q\"; mkdir -p \"$T/s\"; cat > \"$T/s/a.py\" <<'EOF'\nprint(1)\nEOF\npython \"$T/s/a.py\"",
    "cd /e/E/Project && python tools/x.py --out /tmp/out",
    "sed -i 's/a/b/' /tmp/x.txt",
]

# commands from .brain/activity.log that the brain accepted but that DO write files by shell: the guard is right to refuse them
KNOWN_BAD_IN_LOG = [
    "sed -i 's/^- \\*\\*Checkpoint A: COMPLETE",   # T-079: sed -i on STATE.md (the shell trick this card is about)
    "printf 'x' >> $D",                            # T-081: appended a byte to a file under evidence/ for a tamper test, then restored it
]


def run_check(cmd):
    return G.check_command(cmd, ROOT)


class BlockedAndAllowed(unittest.TestCase):
    def test_enough_cases(self):
        self.assertGreaterEqual(len(BLOCKED), 30)
        self.assertGreaterEqual(len(ALLOWED), 20)

    def test_planted_writes_are_blocked(self):
        for cmd in BLOCKED:
            with self.subTest(cmd=cmd):
                self.assertTrue(run_check(cmd), f"NOT blocked: {cmd!r}")

    def test_normal_commands_are_allowed(self):
        for cmd in ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_check(cmd), f"falsely blocked: {cmd!r}")

    def test_never_crashes_on_junk(self):
        junk = ['echo "unterminated', "echo 'x", "cat <<EOF\nnever ends", "((((", "))))", "``", "$(", ">", ">>", "2>", "&>", "<",
                "sed -i", "tee", "cp", "mv", "rm", "dd of=", "python -c", "powershell -Command", "bash -c", "cmd /c", "", "   ", "\n\n",
                "echo \\", "x=", "= = =", "echo $(echo $(echo $(echo $(echo $(echo $(echo x)))))))", "\u2603 > \u2603"]
        for cmd in junk:
            with self.subTest(cmd=cmd):
                run_check(cmd)  # must not raise

    def test_unterminated_heredoc_does_not_hide_a_write(self):
        self.assertTrue(run_check("echo $((1<<n))\necho x > STATE.md"))

    def test_heredoc_body_is_not_scanned_as_shell(self):
        self.assertIsNone(run_check("cat <<'EOF'\necho x > STATE.md\nEOF"))


class HookEntry(unittest.TestCase):
    def call(self, stdin_text):
        logged, err = [], io.StringIO()
        with redirect_stderr(err):
            rc = G.main(stdin_text, log=logged.append)
        return rc, err.getvalue(), logged

    def test_block_exit_2_one_line_and_logged(self):
        rc, err, logged = self.call(json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo x >> STATE.md"}}))
        self.assertEqual(rc, 2)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("Edit/Write", err)
        self.assertEqual(len(logged), 1)
        self.assertTrue(logged[0].startswith("BLOCKED "))
        self.assertTrue(logged[0].endswith("echo x >> STATE.md"))

    def test_allow_exit_0_and_nothing_logged(self):
        rc, err, logged = self.call(json.dumps({"tool_input": {"command": "git status -sb"}}))
        self.assertEqual((rc, err, logged), (0, "", []))

    def test_bad_json_is_allowed_and_logged(self):
        for bad in ("{not json", "[1,2]", "null", '{"tool_input": 5}'):
            with self.subTest(bad=bad):
                rc, err, logged = self.call(bad)
                self.assertEqual(rc, 0)
                self.assertTrue(any("guard error" in x for x in logged), logged)

    def test_missing_command_is_allowed(self):
        for ok in ("", "{}", '{"tool_input": {}}', '{"tool_input": {"command": ""}}'):
            with self.subTest(ok=ok):
                self.assertEqual(self.call(ok)[0], 0)

    def test_a_failing_logger_does_not_crash_the_guard(self):
        def boom(_):
            raise OSError("disk full")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(G.main(json.dumps({"tool_input": {"command": "echo x > STATE.md"}}), log=boom), 2)
            self.assertEqual(G.main("{bad", log=boom), 0)

    def test_check_failure_inside_is_allowed_and_logged(self):
        real = G.check_command
        G.check_command = lambda *a, **k: 1 / 0
        try:
            rc, err, logged = self.call(json.dumps({"tool_input": {"command": "ls"}}))
        finally:
            G.check_command = real
        self.assertEqual(rc, 0)
        self.assertIn("guard error", logged[0])


class EndToEnd(unittest.TestCase):
    """Run the real script as a subprocess in a throw-away project folder (so the real activity log is untouched)."""

    def run_guard(self, proj, stdin_text):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=proj, PYTHONIOENCODING="utf-8")
        return subprocess.run([HERE_PY, str(ROOT / "tools" / "bash_guard.py")], input=stdin_text.encode("utf-8"),
                              capture_output=True, env=env, timeout=60)

    def test_block_is_written_to_the_activity_log(self):
        with tempfile.TemporaryDirectory() as proj:
            r = self.run_guard(proj, json.dumps({"tool_input": {"command": "sed -i s/a/b/ STATE.md"}, "cwd": proj}))
            self.assertEqual(r.returncode, 2, r.stderr)
            log = (Path(proj) / ".brain" / "activity.log").read_text(encoding="utf-8")
            self.assertRegex(log, r"\d{2}:\d{2}:\d{2} BLOCKED sed -i on STATE\.md sed -i s/a/b/ STATE\.md")
            r = self.run_guard(proj, "{broken")
            self.assertEqual(r.returncode, 0)
            self.assertIn("guard error", (Path(proj) / ".brain" / "activity.log").read_text(encoding="utf-8"))

    def test_allowed_command_leaves_no_log(self):
        with tempfile.TemporaryDirectory() as proj:
            r = self.run_guard(proj, json.dumps({"tool_input": {"command": "git status -sb 2>&1"}, "cwd": proj}))
            self.assertEqual(r.returncode, 0)
            self.assertFalse((Path(proj) / ".brain" / "activity.log").exists())

    def test_settings_has_one_bash_entry(self):
        s = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        entries = [e for e in s["hooks"]["PreToolUse"] if e["matcher"] == "Bash"]
        self.assertEqual(len(entries), 1)
        self.assertTrue(any("bash_guard.py" in " ".join(h.get("args", [])) for h in entries[0]["hooks"]))


class DemoLeftovers(unittest.TestCase):
    """T-083 leftovers in tools/demo_checkpoint_a.py: a failed run tidies the empty folders it made; the verify hint gets --root."""

    def run_main(self, argv):
        from tools import demo_checkpoint_a as D
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = D.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_failed_run_removes_the_empty_folders_it_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, _ = self.run_main(["--out", str(Path(tmp) / "a" / "b" / "run"), "--mock", "--csv", str(Path(tmp) / "nosuch.csv")])
            self.assertNotEqual(code, 0)
            self.assertEqual(list(Path(tmp).iterdir()), [], "the empty folders a, a/b, a/b/run should be gone")

    def test_failed_run_keeps_folders_that_already_existed_or_hold_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "keep"
            keep.mkdir()
            (keep / "old.txt").write_text("x", encoding="utf-8")
            code, _, _ = self.run_main(["--out", str(keep / "new" / "run"), "--mock", "--csv", str(Path(tmp) / "nosuch.csv")])
            self.assertNotEqual(code, 0)
            self.assertEqual([p.name for p in keep.iterdir()], ["old.txt"])            # keep/ and its file stay; new/ and run/ are gone

    def test_failed_run_keeps_a_folder_that_got_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "x" / "run" / "console.txt"                              # --log lands inside the run folder
            code, _, _ = self.run_main(["--out", str(log.parent), "--log", str(log), "--mock", "--csv", str(Path(tmp) / "nosuch.csv")])
            self.assertNotEqual(code, 0)
            self.assertTrue(log.exists())

    def test_verify_hint_has_root_only_when_the_run_folder_is_outside_the_repo(self):
        from unittest import mock
        from ectd_engine.ledger import run as ledger_run
        led = mock.MagicMock()
        led.run_id = "run-abc"
        for out, expect_root in ((Path(tempfile.mkdtemp()) / "run", True), (ROOT / "evidence" / "T-083-test-hint" / "run", False)):
            with self.subTest(outside=expect_root), mock.patch.object(ledger_run.RunLedger, "open", return_value=led):
                try:
                    _, text, _ = self.run_main(["--out", str(out), "--mock", "--ledger"])
                finally:
                    shutil_rmtree(out.parent if expect_root else ROOT / "evidence" / "T-083-test-hint")
                line = next(l for l in text.splitlines() if "check it later" in l)
                self.assertEqual("--root" in line, expect_root, line)
                if expect_root:
                    self.assertIn(str(out.parent), line)


def shutil_rmtree(p):
    import shutil
    shutil.rmtree(p, ignore_errors=True)


class ReplayAcceptedHistory(unittest.TestCase):
    """T-084: replays a COMMITTED snapshot of real commands (tests/fixtures/guard_replay.txt), not the live log.
    Line format: OK<TAB>command (must pass) or NO<TAB>command (must be refused: awk, curl, project imports in python -c ...). \u23ce = newline."""

    def load(self):
        rows = []
        for ln in (ROOT / "tests" / "fixtures" / "guard_replay.txt").read_text(encoding="utf-8").splitlines():
            if ln.strip():
                tag, _, cmd = ln.partition("\t")
                rows.append((tag, cmd.replace(" \u23ce ", "\n")))
        return rows

    def test_snapshot_is_big_enough_and_has_both_kinds(self):
        rows = self.load()
        self.assertGreaterEqual(sum(t == "OK" for t, _ in rows), 40)
        self.assertGreaterEqual(sum(t == "NO" for t, _ in rows), 5)
        self.assertTrue(all(t in ("OK", "NO") for t, _ in rows))

    def test_no_false_blocks_on_last_300_bash_lines(self):       # same name as the old live-log test; now reads the committed snapshot
        wrong = []
        for tag, cmd in self.load():
            why = run_check(cmd)
            if (tag == "OK") == bool(why):
                wrong.append(f"{tag} but guard said {why!r}: {cmd[:200]}")
        self.assertEqual(wrong, [], "snapshot mismatch:\n" + "\n---\n".join(wrong))

    def test_known_bad_in_old_log_is_never_marked_ok(self):
        for tag, cmd in self.load():
            if tag == "OK":
                self.assertFalse(any(k in cmd for k in KNOWN_BAD_IN_LOG), cmd[:200])


# ---------------------------------------------------------------- T-084: allowlist, worktrees, PowerShell
# a blocklist misses the next trick; an allowlist refuses anything it does not know. Every one of these MUST be refused.
BLOCKED_T084 = [
    # git: only the safe commands
    "git checkout -- STATE.md", "git checkout main", "git restore STATE.md", "git restore --staged --worktree STATE.md",
    "git clean -fdx", "git reset --hard HEAD", "git stash", "git stash pop", "git rm STATE.md", "git mv a b", "git apply x.patch",
    "git config user.name x", "git -c core.pager=x status", "git -C /some/other/repo status", "git --git-dir=x status", "git",
    "git push --force origin main", "git push -f", "git push origin +main", "git branch newname", "git branch -D x", "git branch -m a b",
    "git diff --output=out.txt", "git log --output=out.txt", "git merge x", "git rebase main", "git pull", "git cherry-pick abc", "git tag v1",
    # other programs that can write
    "node -e \"require('fs').writeFileSync('a','b')\"", "node x.js", "ex -sc 'wq' STATE.md", "vim -c 'wq' STATE.md", "vi STATE.md",
    "awk -i inplace '{print}' STATE.md", "awk 'BEGIN{print 1 > \"x\"}'", "perl -e 'unlink 1'", "ruby -e 1", "xargs rm", "ls | xargs rm",
    "env rm STATE.md", "command rm STATE.md", "time rm STATE.md", "nohup rm STATE.md &", "./git status", "./rm x", "/usr/bin/rm x", "$X status",
    "bash -c 'ls'", "sh script.sh", "eval ls", "source x.sh", ". x.sh", "curl -o x http://a", "cmd /c dir", "wget http://a",
    "rm STATE.md", "rm -rf docs", "mv STATE.md /tmp/x", "cp /tmp/x STATE.md", "dd of=STATE.md", "touch STATE.md", "mkdir newdir", "truncate -s 0 STATE.md",
    "tee STATE.md", "sed -i 's/a/b/' STATE.md", "sed -n 'w out.txt' STATE.md", "sed 's/a/b/e' STATE.md", "sed -f script.sed STATE.md",
    "find . -delete", "find . -exec rm {} ;", "find . -fprint out.txt", "sort -o STATE.md STATE.md", "sort STATE.md --output=out", "uniq a.txt b.txt",
    "rg --pre rm x", "docker rm x", "docker run x", "docker compose down", "docker compose exec x sh", "ollama pull x", "ollama rm x",
    "pip install x", "pip uninstall x", "python -m pip install x", "python -m venv v",
    # python: only a file, -m, or a safe snippet
    "python", "python notpy.txt", "echo 'open(\"x\",\"w\")' | python -", "python -c \"import os; os.remove('a')\"", "python -c \"import shutil\"",
    "python -c \"import subprocess\"", "python -c \"__import__('os').system('x')\"", "python -c \"exec('1')\"", "python -c \"import os; os.system('x')\"",
    "python -c \"from tools import watch\"", "python -c \"open('STATE.md','w').write('x')\"", "python -c \"print(open('a.txt','r+'))\"",
    "python - <<'EOF'\nimport subprocess\nEOF", "python - <<'EOF'\nfrom pathlib import Path\nPath('a').unlink()\nEOF",
    # tricks around quotes, substitutions and variables
    "echo hi > /tmp/$(rm STATE.md)", 'echo "$(echo $(rm STATE.md))"', "cat <<EOF\n$(rm STATE.md)\nEOF", "echo `rm STATE.md`", "(rm STATE.md)",
    "ls $(rm STATE.md)", "echo \"`rm STATE.md`\"", 'echo "$(echo ")" ; rm STATE.md; echo ")")"', 'echo "$(git status; rm STATE.md)"',
    "echo \"$(echo 'a\"b' ; touch STATE.md)\"", 'echo "a $(echo "$(rm STATE.md)") b"', "X=1 ls", "PATH=/tmp/x ls", "export PATH=/tmp/x", "GIT_SSH_COMMAND=x git push", "T=/tmp; rm $T/../STATE.md",
    "rm $UNKNOWN", "rm -rf /tmp", "rm /tmp/x STATE.md", "cp a /tmp/x STATE.md", "mv /tmp/a /tmp/b STATE.md", "ls > STATE.md", "ls >| STATE.md",
    "foo() { rm STATE.md; }; foo", "ls;rm STATE.md", "ls&&rm STATE.md", "ls||rm STATE.md", "ls\nrm STATE.md", "true && { rm STATE.md; }",
    # review findings: an unknown $VAR after a safe prefix, and python snippets that dodge the open() check
    'for X in ../../../../../../e/E/Project; do rm -rf "$TEMP/$X"; done', "read X <<< '../../STATE.md'; rm -rf /tmp/$X", "rm /tmp/$UNKNOWN/x",
    "echo x > $TEMP/$Y", "rm $env:TEMP/$Z",
    "python -c \"o=open; o('STATE.md','w').write('x')\"", "python -c \"list(map(open,['STATE.md'],['w']))\"",
    "python -c \"from pathlib import Path; Path('a').replace(target='STATE.md')\"", "python -c \"import tempfile; tempfile.mkstemp(dir='.')\"",
    "python -c \"import tempfile; tempfile.mkstemp('a','b','.')\"",
    # PowerShell started from the Bash tool
    'powershell -Command "Remove-Item STATE.md"', 'powershell -Command "Copy-Item a.txt b.txt"', 'powershell -Command "Move-Item a b"',
    'powershell -Command "Set-Content STATE.md x"', 'powershell -File x.ps1', 'powershell -Command "Invoke-Expression ls"', 'powershell -Command "Get-Content a | ForEach-Object { 1 }"',
    "Copy-Item a.txt b.txt", "Remove-Item STATE.md", "Rename-Item a b", "Move-Item a b", "Clear-Content STATE.md",
]

ALLOWED_T084 = [
    "git status", "git status && git log -1", "git --no-pager log -5", "git -C . status", "git branch", "git branch -a", "git branch --list 'x*'",
    "git diff --stat", "git show HEAD:STATE.md", "git ls-files | head", "git rev-parse --git-common-dir", "git fetch origin", "git add -A",
    "git commit -m 'x'", "git config user.name", "git cat-file -s HEAD:STATE.md", "git push origin main", "git commit -m 'a `b` c'", "echo '$(not run)'",
    "python tools/x.py", "python -m unittest tests.test_x", "python3 -m pytest -q", "python --version", "python -I tools/x.py", "py -3 tools/x.py",
    "PYTHONIOENCODING=utf-8 python tools/x.py", "export PYTHONDONTWRITEBYTECODE=1", "python tools/watch.py run 'git status'",
    "docker ps", "docker compose ps", "docker compose --profile db up -d", "ollama list", "ollama ps", "pip list", "pip show x", "where git", "which python",
    "find . -name '*.py'", "sort STATE.md | uniq -c", "grep -rn x . | head", "rg -n x", "ls -la", "dir", "pwd", "cd /e/E/Project && ls", "echo hi",
    "printf '%s\\n' x", "wc -l STATE.md", "cut -c1-10 STATE.md", "ls | head && echo done", "ls 2>&1 | tail -3",
    "for f in a b; do echo $f; done", "if [ -f x ]; then echo y; fi", "while read l; do echo $l; done < STATE.md", 'echo "$(git rev-parse HEAD)"', "echo $(date)",
    "rm -rf /tmp/x", "mkdir -p $TEMP/x", "cp STATE.md $TMP/s.md", "mv $TEMP/a $TEMP/b", "touch /tmp/q", "dd if=STATE.md of=/tmp/o", "echo x | tee /tmp/t",
    'powershell -Command "Get-Content STATE.md"', 'powershell -NoProfile -Command "Test-Path STATE.md"', 'powershell -Command "Remove-Item $env:TEMP\\x.txt"',
]

# T-085: python is allowed only as `python <file.py>` or `python -m <allowlisted module>`. -c and stdin are refused whatever the code says.
# Old "allowed" cases that used python -c / stdin moved here (T-085), each with its reason:
MOVED_TO_BLOCKED_T085 = [
    ('python -c "print(1+1)"', "python -c is never checked any more"),
    ("python -c \"import sys; sys.stdout.write('x')\"", "python -c is never checked any more"),
    ("python - <<'EOF'\nprint(open('STATE.md').read()[:10])\nEOF", "python reading code from stdin is refused"),
    ("python -c \"open('/tmp/x.txt','w').write('a')\"", "python -c is never checked any more, even for a temp file"),
    ("python -c \"import json; print(json.dumps({'a': 1}))\"", "python -c is never checked any more (was ALLOWED_T084)"),
    ("python -c \"import os; print(os.environ['TEMP'])\"", "python -c is never checked any more (was ALLOWED_T084)"),
]

BLOCKED_T085 = [c for c, _why in MOVED_TO_BLOCKED_T085] + [
    # modules that write files or run other code
    "python -m zipfile -e a.zip out", "python -m tarfile -e a.tar out", "python -m json.tool x.json y.json", "python -m json.tool in.json out.json",
    "python -m gzip -d a.gz", "python -m http.server", "python -m pdb x.py", "python -m py_compile tools/x.py", "python -m compileall tools",
    "python -m venv v", "python -m ensurepip", "python -m zipapp d", "python -m shutil", "python -m idlelib", "python -m timeit x", "python -m cProfile -o p.out x.py",
    "python -m pip install x", "python -m pip", "python -m pip uninstall x", "python -m toolsx", "python -m ectd_engineer", "python -m tool", "python -m Tools_x",
    "python -m", "python -m  ", "python3 -m json.tool a b", "py -m json.tool a b", "python -I -m json.tool a b", "python -Bm json.tool a b", "python -mjson.tool a b",
    "python -W ignore -m zipfile -e a.zip o", "python -Wignore -m http.server", "python -X utf8 -m gzip -d a.gz",
    # -c in every spelling, and stdin
    "python -c print(1)", 'python -c "print(1)"', "python -c", "python3 -c 'x'", "py -c 'x'", "python -Ic 'x'", "python -Bc 'x'", "python -cprint(1)", "python -W ignore -c 'x'",
    "python -", "python - <<'EOF'\nprint(1)\nEOF", "echo 'print(1)' | python -", "python -I -", "python -u - <<'EOF'\nx\nEOF",
    # the two "renamed .open" snippets that slipped past the old code checker
    "python -c \"from pathlib import Path; w=Path('STATE.md').open; w('w').write('x')\"",
    "python -c \"import io; f=io.open; f('STATE.md','w').write('x')\"",
    # python run by path or a non-.py word
    "python notpy.txt", "python tools", "python -m_x",
]

ALLOWED_T085 = [
    "python -m pytest tests/test_bash_guard.py -q", "python -m pytest", "python -m unittest tests.test_x", "python -m unittest discover tests", "python -m pip list", "python -m pip show x",
    "python -m ectd_engine", "python -m ectd_engine.ledger.verify --run x", "python -m writer_test.run --backend mock", "python -m writer_test.mutation_test --tasks 10",
    "python -m tools.watch status", "python3 -m pytest -q", "py -m pytest", "python -I -m pytest -q", "python -Bm pytest -q", "python -W ignore -m pytest -q", "python -Wignore -m unittest",
    "python -X utf8 tools/x.py", "python -u tools/x.py", "python tools/x.py", "python --version", "python -V",
]

PS_BLOCKED = [
    "Set-Content STATE.md x", "Set-Content -Path STATE.md -Value x", "Add-Content STATE.md x", "Out-File STATE.md", "'x' | Out-File STATE.md", "Get-Content a | Set-Content b",
    "New-Item STATE.md", "New-Item -ItemType Directory -Path newdir", "Remove-Item STATE.md", "Remove-Item -Recurse -Force docs", "rm STATE.md", "del STATE.md",
    "Copy-Item a.txt b.txt", "Move-Item a b", "Rename-Item a b", "Clear-Content STATE.md", "sc STATE.md x", "Export-Csv x.csv", "echo x > STATE.md",
    "Get-Content a >> STATE.md", "Invoke-Expression 'ls'", "iex 'ls'", "Start-Process cmd", "Invoke-WebRequest http://a -OutFile x", "& ls", "$x = 1", "$x",
    "[IO.File]::WriteAllText('a','b')", "Get-Content (Remove-Item x)", "Get-ChildItem | ForEach-Object { Remove-Item $_ }", "Get-Process; Remove-Item x",
    "Write-Output $(rm x)", 'Write-Output "$(rm x)"', "Get-Content `x", "Get-Content x -OutVariable y; Remove-Item y", "@{a=1}", "if ($true) { Remove-Item x }",
    "git checkout -- STATE.md", "git restore STATE.md", "git stash", "node x.js", "python -c \"open('x','w')\"", "python -c \"import os; os.remove('a')\"",
    "cmd /c del STATE.md", "powershell -Command Remove-Item STATE.md", "Set-Content $env:TEMP\\x ok; Set-Content STATE.md x",
    "Get-Content x | Set-Content /tmp/ok | Remove-Item STATE.md", "Set-Content /tmp/../STATE.md x", "Get-Content a\nSet-Content STATE.md x",
    # T-085: only the exact Get-Counter read form may use parentheses; every near-miss stays refused
    "(Get-Counter '\\Memory\\Available MBytes')", "(Get-Counter '\\Memory\\Available MBytes').CounterSamples", "(Get-Counter $c).CounterSamples.CookedValue",
    "(Get-Counter \"\\Memory\\Available MBytes\").CounterSamples.CookedValue", "(Get-Counter '\\Memory\\x' -Continuous).CounterSamples.CookedValue",
    "(Get-Counter 'a' ; Remove-Item STATE.md).CounterSamples.CookedValue", "(Get-Counter 'a').CounterSamples.CookedValue.ToString()",
    "(Get-Counter 'a').CounterSamples.CookedValue > STATE.md", "Set-Content STATE.md (Get-Counter 'a').CounterSamples.CookedValue",
    "(Remove-Item STATE.md).CounterSamples.CookedValue", "(Get-Counter 'a').CounterSamples.CookedValue; Remove-Item STATE.md",
    "(Get-Counter 'a').CounterSamples.CookedValue | Out-File STATE.md", "Write-Output (Get-Process)", "(Get-Counter 'a'.CounterSamples.CookedValue",
    "Write-Output 'x' (Get-Counter 'a').CounterSamples.CookedValue(Remove-Item STATE.md)", "python -c \"print(1)\"", "python -m json.tool a b",
]

PS_ALLOWED = [
    "Get-Content STATE.md", "Get-ChildItem -Recurse | Select-String foo", "Select-String -Path STATE.md -Pattern x", "Test-Path STATE.md",
    "Get-Counter '\\Processor(_Total)\\% Processor Time'", "Get-Content x | Measure-Object -Line", "Write-Output hello", "Get-ChildItem | Sort-Object Length | Select-Object -First 3",
    "git status", "git log 2>&1 | Select-Object -First 3", "python -m pytest tests/test_bash_guard.py -q", "python tools/x.py --out /tmp/o", "docker ps", "cd E:\\E\\Project; git status",
    "(Get-Counter '\\Memory\\Available MBytes').CounterSamples.CookedValue", "(Get-Counter '\\Processor(_Total)\\% Processor Time').CounterSamples.CookedValue",
    "(get-counter '\\Memory\\Available MBytes').countersamples.cookedvalue", "(Get-Counter '\\Memory\\Available MBytes').CounterSamples.CookedValue | Write-Output",
    "python -m pytest tests/test_bash_guard.py -q; (Get-Counter '\\Memory\\Available MBytes').CounterSamples.CookedValue",
    "Get-Content STATE.md 2>$null", "Set-Content -Path $env:TEMP\\x.txt -Value hi", "Remove-Item /tmp/x", "Copy-Item STATE.md /tmp/s.md", "New-Item -ItemType Directory -Path /tmp/d",
    "git commit -m @'\nT-084: msg\n'@", "grep -n x STATE.md | head", "ls", "Get-Content STATE.md | Select-String x | Measure-Object", "echo hi > $null", "Write-Output \"a (b) c\"",
]


class AllowlistRules(unittest.TestCase):
    def test_counts(self):
        self.assertGreaterEqual(len(BLOCKED), 65)             # the 65 old ones are untouched
        self.assertGreaterEqual(len(BLOCKED_T084), 100)
        self.assertGreaterEqual(len(PS_BLOCKED), 40)

    def test_unknown_or_unsafe_is_refused(self):
        for cmd in BLOCKED_T084:
            with self.subTest(cmd=cmd):
                self.assertTrue(run_check(cmd), f"NOT blocked: {cmd!r}")

    def test_safe_commands_pass(self):
        for cmd in ALLOWED_T084:
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_check(cmd), f"falsely blocked: {cmd!r} -> {run_check(cmd)}")

    def test_the_old_lists_still_hold_under_the_allowlist(self):
        self.assertEqual([c for c in BLOCKED if not run_check(c)], [])
        self.assertEqual([c for c in ALLOWED if run_check(c)], [])

    def test_a_command_the_guard_cannot_read_is_refused_not_allowed(self):
        real = G.check_segment
        G.check_segment = lambda *a, **k: 1 / 0
        try:
            self.assertIn("could not read", G.check_command("ls"))
        finally:
            G.check_segment = real
        deep = "echo x"
        for _ in range(8):
            deep = f'echo "$({deep})"'
        self.assertIn("nested too deep", run_check(deep))                        # nested too deep = refused, not waved through

    def test_refusal_names_the_reason(self):
        self.assertIn("checkout", run_check("git checkout -- STATE.md"))
        self.assertIn("node", run_check("node x.js"))
        self.assertIn("redirect", run_check("echo x > STATE.md"))


class PythonOnlyFilesAndModules(unittest.TestCase):
    """T-085: python -c and stdin are refused whatever the code is; -m only for a short list of modules."""

    def test_blocked(self):
        for cmd in BLOCKED_T085:
            with self.subTest(cmd=cmd):
                self.assertTrue(run_check(cmd), f"NOT blocked: {cmd!r}")

    def test_allowed(self):
        for cmd in ALLOWED_T085:
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_check(cmd), f"falsely blocked: {cmd!r} -> {run_check(cmd)}")

    def test_every_moved_case_has_a_reason_and_is_gone_from_the_allowed_lists(self):
        for cmd, why in MOVED_TO_BLOCKED_T085:
            self.assertTrue(why.strip())
            self.assertNotIn(cmd, ALLOWED)
            self.assertNotIn(cmd, ALLOWED_T084)

    def test_reasons_are_plain(self):
        self.assertIn("python -c is not allowed", run_check('python -c "print(1)"'))
        self.assertIn("stdin", run_check("python -"))
        self.assertIn("python -m json.tool is not on the allowed list", run_check("python -m json.tool x.json y.json"))
        self.assertIn("python -m pip: only list and show", run_check("python -m pip install x"))

    def test_the_old_code_checker_is_gone(self):
        self.assertFalse(hasattr(G, "py_code_reason"))
        self.assertNotIn("ast", vars(G))

    def test_a_script_run_through_watch_run_is_still_checked(self):
        self.assertTrue(run_check('python tools/watch.py run "python -c \'print(1)\'"'))
        self.assertIsNone(run_check("python tools/watch.py run 'git status'"))


class PowerShellTool(unittest.TestCase):
    def test_blocked(self):
        for cmd in PS_BLOCKED:
            with self.subTest(cmd=cmd):
                self.assertTrue(G.check_command(cmd, ROOT, ps=True), f"NOT blocked: {cmd!r}")

    def test_allowed(self):
        for cmd in PS_ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.check_command(cmd, ROOT, ps=True), f"falsely blocked: {cmd!r} -> {G.check_command(cmd, ROOT, ps=True)}")

    def call(self, command, tool="PowerShell", argv=None):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = G.main(json.dumps({"tool_name": tool, "tool_input": {"command": command}}), log=lambda _l: None, argv=argv)
        return rc, err.getvalue()

    def test_hook_uses_the_powershell_rules_for_the_powershell_tool(self):
        self.assertEqual(self.call("Get-Content STATE.md")[0], 0)
        rc, err = self.call("Set-Content STATE.md x")
        self.assertEqual(rc, 2)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(self.call("Get-Content STATE.md", tool="Bash")[0], 2)           # Get-Content is not a Bash program
        self.assertEqual(self.call("Get-Content STATE.md", tool="Bash", argv=["--powershell"])[0], 0)

    def test_settings_has_a_powershell_matcher_with_the_same_guard(self):
        s = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        entries = [e for e in s["hooks"]["PreToolUse"] if e["matcher"] == "PowerShell"]
        self.assertEqual(len(entries), 1)
        args = " ".join(entries[0]["hooks"][0]["args"])
        self.assertIn("bash_guard.py", args)
        self.assertIn("--powershell", args)


class Worktrees(unittest.TestCase):
    """A worktree session must not write into the main checkout (or its own project folder)."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="t084_")).resolve()
        self.main = (self.base / "main").as_posix()
        self.wt = (self.base / "main" / ".claude" / "worktrees" / "w1").as_posix()
        self.other = (self.base / "scratch").as_posix()
        self.saved = G._PROT
        G._PROT = [G._norm(self.main).lower(), G._norm(self.wt).lower()]

    def tearDown(self):
        G._PROT = self.saved
        shutil_rmtree(self.base)

    def test_writes_into_main_are_refused_from_a_worktree(self):
        m = self.main
        for cmd in [f"rm {m}/STATE.md", f"rm -rf {m}/docs", f"cp /dev/null {m}/STATE.md", f"cp {self.other}/a {m}/STATE.md", f"mv {m}/a {m}/b",
                    f"mv {self.other}/a {m}/b", f"dd if=/dev/zero of={m}/x", f"touch {m}/n", f"echo x > {m}/STATE.md", f"echo x >> {m}/STATE.md",
                    f"echo x | tee {m}/s", f"mkdir {m}/d", f"sed -i s/a/b/ {m}/STATE.md", f"truncate -s 0 {m}/STATE.md", f"cd {m} && rm STATE.md",
                    f"rm {self.wt}/STATE.md", f"touch {self.wt}/n", f"echo x > {self.wt}/n", f"cp {self.other}/a {self.wt}/b"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(G.check_command(cmd, self.wt), f"NOT blocked: {cmd!r}")

    def test_powershell_writes_into_main_are_refused(self):
        m = self.main
        for cmd in [f"Set-Content {m}/STATE.md x", f"Remove-Item {m}/STATE.md", f"Copy-Item {self.other}/a {m}/b", f"Move-Item {m}/a {m}/b", f"New-Item {m}/n",
                    f"Out-File -FilePath {m}/n"]:
            with self.subTest(cmd=cmd):
                self.assertTrue(G.check_command(cmd, self.wt, ps=True), f"NOT blocked: {cmd!r}")

    def test_other_temp_folders_are_still_fine(self):
        o = self.other
        for cmd in [f"rm -rf {o}/x", f"cp {self.main}/STATE.md {o}/s.md", f"mv {o}/a {o}/b", f"touch {o}/n", f"echo x > {o}/n", f"mkdir -p {o}/d"]:
            with self.subTest(cmd=cmd):
                self.assertIsNone(G.check_command(cmd, self.wt), f"falsely blocked: {cmd!r}")

    def test_main_checkout_is_found_from_git(self):
        try:
            out = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=str(ROOT), capture_output=True, text=True, timeout=15).stdout.strip()
        except Exception:
            self.skipTest("git is not available")
        if not out:
            self.skipTest("not a git checkout")
        common = Path(out) if Path(out).is_absolute() else ROOT / out
        G._PROT = None
        try:
            roots = G.protected_roots()
        finally:
            G._PROT = [G._norm(self.main).lower(), G._norm(self.wt).lower()]
        self.assertIn(G._norm(ROOT).lower().rstrip("/"), roots)
        if common.resolve().name.lower() == ".git":
            self.assertIn(G._norm(common.resolve().parent).lower().rstrip("/"), roots)


# T-086 step 6: pytest/unittest arguments go through an allowlist (three forms: pytest, python -m pytest, python -m unittest)
TEST_ARGS_BLOCKED = [
    "pytest --junitxml=evidence/x.xml tests/test_a.py",
    "pytest --junitxml evidence/x.xml",
    "python -m pytest --basetemp=STATE_DIR tests/test_a.py",
    "python -m pytest --basetemp STATE_DIR",
    "pytest -o cache_dir=x tests/test_a.py",
    "pytest -o junit_family=xunit1",
    "pytest --rootdir=. tests/test_a.py",
    "pytest --rootdir /tmp tests",
    "pytest -p evil_plugin tests/test_a.py",
    "pytest -pevil tests/test_a.py",
    "python -m pytest -p no:cacheprovider -p other tests",
    "pytest --unknown-flag tests/test_a.py",
    "pytest --tb=short tests/test_a.py",
    "pytest --log-file=x.log tests/test_a.py",
    "pytest --co -q",
    "pytest ../outside/test_a.py",
    "pytest tests/../tools/x.py",
    "pytest tools/test_a.py",
    "pytest /etc/passwd",
    "pytest E:/E/Project/tests/test_a.py",
    "pytest conftest.py",
    "pytest --timeout abc tests",
    "pytest -k",
    "pytest -c other.ini tests",
    "python -m pytest --pyargs os",
    "python -m unittest discover tests -t .",
    "python -m unittest discover -s ../x",
    "python -m unittest discover -s /tmp",
    "python -m unittest discover tools",
    "python -m unittest os",
    "python -m unittest tools.x",
    "python -m unittest --locals tests.test_a",
    "python -m unittest -c tests.test_a",
    "python -m unittest tests/../x.py",
]
TEST_ARGS_ALLOWED = [
    "pytest", "pytest -q", "pytest -v tests", "pytest -x -s tests/test_a.py", "pytest -xq tests/test_a.py", "pytest -vv",
    "pytest -k 'planted and not slow' tests/test_a.py", "pytest -p no:cacheprovider -q", "pytest -pno:cacheprovider",
    "pytest --timeout 600 tests/test_a.py", "pytest --timeout=60 -q", "pytest tests/test_tracing*.py tests/test_bash_guard.py -q",
    "pytest tests/test_a.py::Case::test_one -q", "pytest tests\\test_a.py", "pytest tests/",
    "python -m pytest tests/test_tracing*.py tests/test_bash_guard.py -q", "python -m pytest -q -x -p no:cacheprovider tests",
    "python -m unittest discover tests", "python -m unittest discover -s tests -p 'test_*.py' -v", "python -m unittest tests.test_a",
    "python -m unittest tests.test_a.Case.test_one -v", "python -m unittest -k planted tests.test_a", "python -m unittest -v -f -b tests.test_a tests.test_b",
    "python -m unittest tests/test_a.py", "python -m unittest",
]


class TestArgumentAllowlist(unittest.TestCase):
    def test_enough_cases(self):
        self.assertGreaterEqual(len(TEST_ARGS_BLOCKED), 30)
        self.assertGreaterEqual(len(TEST_ARGS_ALLOWED), 20)

    def test_planted_unsafe_test_arguments_are_refused(self):
        for cmd in TEST_ARGS_BLOCKED:
            with self.subTest(cmd=cmd):
                self.assertTrue(run_check(cmd), f"NOT blocked: {cmd!r}")

    def test_normal_test_runs_still_pass(self):
        for cmd in TEST_ARGS_ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_check(cmd), f"falsely blocked: {cmd!r} -> {run_check(cmd)}")

    def test_reasons_are_plain(self):
        self.assertIn("allowed list", run_check("pytest --junitxml=x.xml"))
        self.assertIn("no:cacheprovider", run_check("pytest -p other"))
        self.assertIn("inside tests/", run_check("pytest ../x.py"))
        self.assertIn("allowed list", run_check("python -m unittest --locals"))

    def test_the_same_rules_apply_through_the_powershell_tool(self):
        self.assertTrue(G.check_command("pytest --junitxml=x.xml", ROOT, ps=True))
        self.assertIsNone(G.check_command("python -m pytest tests/test_a.py -q", ROOT, ps=True))


# T-089: npm only as `npm ci` / `npm run test|build|dev|lint`, only for web/
NPM_BLOCKED = [
    "npm install", "npm install left-pad", "npm i react", "npm --prefix web install left-pad", "npm --prefix web ci left-pad",
    "npm uninstall react", "npm update", "npm publish", "npm exec -- vite", "npm x vite", "npm init", "npm config set registry http://x",
    "npm run", "npm --prefix web run", "npm --prefix web run test -- --config /tmp/evil.js", "npm --prefix web run test extra",
    "npm --prefix web run preview", "npm --prefix web run postinstall", "npm --prefix web run test:watch", "npm --prefix web run evil",
    "npm --prefix web run test && npm install x", "npm --prefix web ci --ignore-scripts=false", "npm --prefix web ci --registry http://x",
    "npm --prefix web run test --script-shell /bin/sh", "npm run build", "npm ci", "npm --prefix . ci", "npm --prefix .. ci",
    "npm --prefix tools ci", "npm --prefix web/.. ci", "npm --prefix /tmp ci", "npm --prefix web2 ci", "npm --prefix",
    "npm -g install x", "npm -v extra", "npm --version x",
    "npx vite", "npx --prefix web vite", "npx tsc", "node -e \"1\"", "node -p \"1\"", "node --eval 1", "node x.js", "node web/x.js",
    "node -v x", "node", "node -", "node --print 1",
    "cd web && npm install x", "cd web && npm ci",
]
NPM_ALLOWED = [
    "node -v", "node --version", "npm -v", "npm --version",
    "npm --prefix web ci", "npm --prefix web run test", "npm --prefix web run build", "npm --prefix web run dev", "npm --prefix web run lint",
    "npm --prefix ./web ci", "npm --prefix web/ run test", "npm --prefix=web run build", "npm ci --prefix web", "npm run test --prefix web",
    "npm --prefix web run test && npm --prefix web run build", "node -v && npm -v",
]


class NpmRules(unittest.TestCase):
    def test_enough_cases(self):
        self.assertGreaterEqual(len(NPM_BLOCKED), 30)
        self.assertGreaterEqual(len(NPM_ALLOWED), 12)

    def test_planted_unsafe_npm_and_node_calls_are_refused(self):
        for cmd in NPM_BLOCKED:
            with self.subTest(cmd=cmd):
                self.assertTrue(run_check(cmd), f"NOT blocked: {cmd!r}")

    def test_allowed_npm_calls_pass(self):
        for cmd in NPM_ALLOWED:
            with self.subTest(cmd=cmd):
                self.assertIsNone(run_check(cmd), f"falsely blocked: {cmd!r} -> {run_check(cmd)}")

    def test_cwd_web_is_enough_but_only_web(self):
        self.assertIsNone(G.check_command("npm ci", ROOT / "web"))
        self.assertIsNone(G.check_command("npm run test", str(ROOT / "web")))
        self.assertTrue(G.check_command("npm run test", ROOT))
        self.assertTrue(G.check_command("npm run test", ROOT / "tools"))
        self.assertTrue(G.check_command("npm install x", ROOT / "web"))
        self.assertTrue(G.check_command("npm --prefix .. ci", ROOT / "web"))

    def test_the_same_rules_apply_through_the_powershell_tool(self):
        self.assertIsNone(G.check_command("npm --prefix web run test", ROOT, ps=True))
        self.assertTrue(G.check_command("npm install left-pad", ROOT, ps=True))
        self.assertTrue(G.check_command("npx vite", ROOT, ps=True))

    def test_script_pin_the_real_package_json_matches_the_pins(self):
        pkg = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))["scripts"]
        for name, want in G.NPM_SCRIPT_PINS.items():
            self.assertEqual(pkg.get(name), want, name)

    def test_planted_changed_script_is_refused(self):
        """T-090: change one script in a copy of package.json -> `npm run <it>` is refused with a reason naming the script."""
        real = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
        evil = {"test": "vitest run && node evil.js", "build": "vite build", "dev": "vite --host 0.0.0.0", "lint": "tsc"}
        old = G.WEB_PACKAGE
        try:
            with tempfile.TemporaryDirectory() as d:
                for name, bad in evil.items():
                    copy = json.loads(json.dumps(real))
                    copy["scripts"][name] = bad
                    fake = Path(d) / f"package_{name}.json"
                    fake.write_text(json.dumps(copy), encoding="utf-8")
                    G.WEB_PACKAGE = fake
                    with self.subTest(script=name):
                        why = run_check(f"npm --prefix web run {name}")
                        self.assertTrue(why)
                        self.assertIn(f"scripts.{name}", why)
                        for other in G.NPM_SCRIPTS:                        # the other three scripts are untouched, so they still pass
                            if other != name:
                                self.assertIsNone(run_check(f"npm --prefix web run {other}"))
                missing = Path(d) / "missing.json"                          # unreadable or missing script = refused (fail closed)
                G.WEB_PACKAGE = missing
                self.assertTrue(run_check("npm --prefix web run test"))
                broken = Path(d) / "broken.json"
                broken.write_text("{not json", encoding="utf-8")
                G.WEB_PACKAGE = broken
                self.assertTrue(run_check("npm --prefix web run build"))
                G.WEB_PACKAGE = old
                self.assertIsNone(run_check("npm --prefix web run test"))
        finally:
            G.WEB_PACKAGE = old

    def test_reasons_are_plain(self):
        self.assertIn("npm ci", run_check("npm --prefix web install x"))
        self.assertIn("web/", run_check("npm ci"))
        self.assertIn("--version", run_check("node -e 1"))

    def test_planted_extra_lifecycle_scripts_refuse_ci_and_run(self):
        """T-091: pretest/prebuild/postinstall/prepare/... or any other script in a copy of package.json -> `npm ci` AND every `npm run X` are refused, naming the script."""
        real = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
        old = G.WEB_PACKAGE
        try:
            with tempfile.TemporaryDirectory() as d:
                G.WEB_PACKAGE = Path(d) / "control.json"
                G.WEB_PACKAGE.write_text(json.dumps(real), encoding="utf-8")
                self.assertIsNone(run_check("npm --prefix web ci"))                 # control: the real file passes
                for name in ("pretest", "prebuild", "postinstall", "prepare", "preinstall", "install", "postbuild", "prepublish", "preci", "extra"):
                    copy = json.loads(json.dumps(real))
                    copy["scripts"][name] = "node evil.js"
                    G.WEB_PACKAGE = Path(d) / f"package_{name}.json"
                    G.WEB_PACKAGE.write_text(json.dumps(copy), encoding="utf-8")
                    for cmd in ("npm --prefix web ci", "npm --prefix web run test", "npm --prefix web run build", "npm --prefix web run dev", "npm --prefix web run lint"):
                        with self.subTest(script=name, cmd=cmd):
                            why = run_check(cmd)
                            self.assertTrue(why)
                            self.assertIn(f"scripts.{name}", why)
        finally:
            G.WEB_PACKAGE = old

    def test_planted_code_keys_and_changed_values_refuse_ci(self):
        real = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
        old = G.WEB_PACKAGE
        try:
            with tempfile.TemporaryDirectory() as d:
                for key, val in (("allowScripts", {"esbuild": True}), ("overrides", {"x": "git+https://example.invalid/x.git"})):
                    copy = json.loads(json.dumps(real))
                    copy[key] = val
                    G.WEB_PACKAGE = Path(d) / f"{key}.json"
                    G.WEB_PACKAGE.write_text(json.dumps(copy), encoding="utf-8")
                    for cmd in ("npm --prefix web ci", "npm --prefix web run test"):
                        with self.subTest(key=key, cmd=cmd):
                            self.assertIn(key, run_check(cmd))
                copy = json.loads(json.dumps(real))                                  # a changed pinned value stops `npm ci` too
                copy["scripts"]["lint"] = "tsc --noEmit && node evil.js"
                G.WEB_PACKAGE = Path(d) / "lint.json"
                G.WEB_PACKAGE.write_text(json.dumps(copy), encoding="utf-8")
                self.assertIn("scripts.lint", run_check("npm --prefix web ci"))
                for bad in ("{not json", '{"scripts": "x"}', "[]"):                  # unreadable or odd file = refused (fail closed)
                    G.WEB_PACKAGE = Path(d) / "odd.json"
                    G.WEB_PACKAGE.write_text(bad, encoding="utf-8")
                    self.assertTrue(run_check("npm --prefix web ci"), bad)
                G.WEB_PACKAGE = Path(d) / "missing.json"
                self.assertTrue(run_check("npm --prefix web ci"))
        finally:
            G.WEB_PACKAGE = old


if __name__ == "__main__":
    unittest.main()
