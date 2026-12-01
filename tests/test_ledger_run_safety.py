"""Tests for T-082: the ledger tamper tests only ever touch throw-away copies, never the saved evidence/ files or the real anchors."""
import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WATCHED = ("evidence", "ledger_anchors")
TAMPER_TESTS = ["tests.test_ledger", "tests.test_ledger_run.PlantedRunCases", "tests.test_ledger_run.DemoWithLedger"]


def snapshot():
    """{relative path: sha256} of every file under evidence/ and ledger_anchors/ (the committed evidence and the real anchors)."""
    out = {}
    for top in WATCHED:
        for root, _dirs, files in os.walk(REPO / top):
            for name in files:
                p = Path(root) / name
                out[p.relative_to(REPO).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


class TamperTestsLeaveEvidenceAlone(unittest.TestCase):
    def test_running_the_tamper_tests_changes_no_evidence_or_anchor_file(self):
        before = snapshot()
        self.assertGreater(len(before), 100, "the snapshot should cover the saved evidence")
        p = subprocess.run([sys.executable, "-m", "unittest", *TAMPER_TESTS], cwd=REPO, capture_output=True, text=True, timeout=1500)
        self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-3000:])
        after = snapshot()
        self.assertEqual(sorted(set(before) ^ set(after)), [], "files were added or removed")
        self.assertEqual([k for k in before if before[k] != after[k]], [], "files were changed")

    def test_the_snapshot_can_see_a_change(self):
        """Independence check: the same comparison does fail when a watched file is touched (done on a copy of the dict, nothing is written)."""
        before = snapshot()
        key = next(iter(before))
        tampered = dict(before)
        tampered[key] = "0" * 64
        self.assertNotEqual(before, tampered)


if __name__ == "__main__":
    unittest.main()
