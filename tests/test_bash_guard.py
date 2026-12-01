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
    'python -c "print(1+1)"',
    "python -c \"import sys; sys.stdout.write('x')\"",
    "python - <<'EOF'\nprint(open('STATE.md').read()[:10])\nEOF",
    "python -c \"open('/tmp/x.txt','w').write('a')\"",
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
    def test_no_false_blocks_on_last_300_bash_lines(self):
        log = ROOT / ".brain" / "activity.log"
        if not log.exists():
            self.skipTest("no .brain/activity.log on this machine")
        cmds = []
        for ln in log.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"^\S+ Bash (.*)$", ln)
            if m and not m.group(1).startswith("BLOCKED"):
                cmds.append(m.group(1).replace(" \u23ce ", "\n"))
        blocked = [c for c in cmds[-300:] if run_check(c)]
        unexpected = [c for c in blocked if not any(k in c for k in KNOWN_BAD_IN_LOG)]
        self.assertEqual(unexpected, [], "false blocks:\n" + "\n---\n".join(c[:300] for c in unexpected))


if __name__ == "__main__":
    unittest.main()
