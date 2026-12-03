"""Tests for T-088: every file whose hash the ledger holds comes back from git (as a fresh clone would get it) with exactly that hash."""
import hashlib
import json
import subprocess
import unittest
from pathlib import Path

from ectd_engine.ledger import core

ROOT = Path(__file__).resolve().parent.parent
CSV_REL = "data/stability/finerenone_stability.csv"
NEW_RUN_DIR = "evidence/T-088/mock1"
CRLF_NOTE = "written with CRLF before T-088"

# Mismatches that already exist in old, append-only evidence (old ledger rows and old files are never edited).
# key = (run id, kind); kind is one of: html, docx, trace, graph, csv. Filled from the first real check; every entry has the same reason.
KNOWN = {
    ("run-bebaf020eb70", "graph"): CRLF_NOTE,       # evidence/T-081/mock1
    ("run-a061f0bf8d02", "graph"): CRLF_NOTE,       # evidence/T-082/mock1
    ("run-8a740e01f8ce", "graph"): CRLF_NOTE,       # evidence/T-086/mock1
}


def blob(spec):
    """Bytes of `git cat-file --filters <spec>` (what a checkout would write), or None if git has no such file."""
    try:
        out = subprocess.run(["git", "cat-file", "--filters", spec], cwd=ROOT, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def in_git(rel):
    """The file's bytes as git would give them: from the last commit, or (new, staged files) from the index."""
    return blob("HEAD:" + rel) if blob("HEAD:" + rel) is not None else blob(":" + rel)


def rel_of(path_text):
    """A ledger path (relative, or an old absolute one inside the repo) as a repo-relative forward-slash path; None if outside the repo."""
    p = Path(path_text)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(ROOT.resolve()).as_posix()
        except ValueError:
            return None
    return p.as_posix()


def ledger_checks(rows):
    """[(run_id, kind, rel path, expected sha)] for every hashed file the ledger names (RENDER html+docx, TRACE, GRAPH_WRITTEN, input CSV)."""
    runs = {}
    for r in rows:
        body = core.parse_payload_strict(r[4])
        if isinstance(body, dict) and body.get("run_id"):
            runs.setdefault(body["run_id"], []).append((r[3], body))
    out = []
    for run_id, evs in runs.items():
        render = next((b for t, b in reversed(evs) if t == "RENDER"), None)
        for t, b in evs:
            if t == "RUN_START" and b.get("input_csv_sha256") not in (None, "n/a", "MISSING") and b.get("mode") in ("mock", "real"):
                out.append((run_id, "csv", CSV_REL, b["input_csv_sha256"]))
            if t == "TRACE":
                out.append((run_id, "trace", rel_of(b["trace_path"]), b["trace_sha256"]))
            if t == "GRAPH_WRITTEN":
                gp = b.get("graph_path") or (str((Path(render["docx_path"]).parent.parent / "graph_snapshot.json").as_posix()) if render else None)
                if gp:
                    out.append((run_id, "graph", rel_of(gp), b["graph_sha256"]))
        if render:
            out.append((run_id, "html", rel_of(render["html_path"]), render["html_sha256"]))
            out.append((run_id, "docx", rel_of(render["docx_path"]), render["docx_sha256"]))
    return [c for c in out if c[2]]


def mismatches(rows):
    """[(run_id, kind, path, why)] for files that git returns with another hash than the ledger holds. Files not in git are skipped."""
    bad, checked = [], 0
    for run_id, kind, rel, want in ledger_checks(rows):
        data = in_git(rel)
        if data is None:
            continue
        checked += 1
        if hashlib.sha256(data).hexdigest() != want:
            bad.append((run_id, kind, rel, "git gives another hash than the ledger"))
    return bad, checked


def real_rows():
    from ectd_engine.db import postgres
    conn = postgres.connect()
    try:
        return core.fetch_rows(conn)
    finally:
        conn.close()


class EvidenceHashes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.rows = real_rows()
        except Exception as e:  # noqa: BLE001 - no database: nothing to compare with
            raise unittest.SkipTest(f"real ledger not reachable: {e}")
        if blob("HEAD:.gitattributes") is None:
            raise unittest.SkipTest("git is not available")

    def test_every_hashed_file_in_git_matches_the_ledger_except_the_known_old_ones(self):
        bad, checked = mismatches(self.rows)
        self.assertGreater(checked, 0, "no ledger-hashed file was found in git: the check did nothing")
        unknown = [b for b in bad if (b[0], b[1]) not in KNOWN]
        self.assertEqual(unknown, [], "files whose git hash differs from the ledger and are not on the KNOWN list")

    def test_known_list_has_no_stale_entries(self):
        bad = {(b[0], b[1]) for b in mismatches(self.rows)[0]}
        stale = [k for k in KNOWN if k not in bad]
        self.assertEqual(stale, [], "entries on the KNOWN list that now match (remove them)")

    def test_known_list_reasons_are_the_crlf_reason(self):
        self.assertTrue(all(v == CRLF_NOTE for v in KNOWN.values()))

    def test_the_new_t088_mock_run_has_zero_mismatches(self):
        res = ROOT / NEW_RUN_DIR / "demo_result.json"
        self.assertTrue(res.is_file(), f"{NEW_RUN_DIR}/demo_result.json is missing: the T-088 mock run was not made")
        run_id = json.loads(res.read_text(encoding="utf-8"))["ledger_run_id"]
        mine = [c for c in ledger_checks(self.rows) if c[0] == run_id]
        self.assertEqual({c[1] for c in mine}, {"csv", "trace", "graph", "html", "docx"}, "the T-088 run lacks a hashed file kind")
        for _, kind, rel, want in mine:
            data = in_git(rel)
            self.assertIsNotNone(data, f"{rel} is not in git (run git add on {NEW_RUN_DIR})")
            self.assertEqual(hashlib.sha256(data).hexdigest(), want, f"{kind}: {rel} does not reproduce its ledger hash from git")

    def test_planted_crlf_copy_is_caught(self):
        """The check can fail: the same bytes with CRLF line ends give a different hash."""
        data = blob("HEAD:.gitattributes")
        crlf = data.replace(b"\r\n", b"\n") if b"\r\n" in data else data.replace(b"\n", b"\r\n")      # the same text with the other line ends
        self.assertNotEqual(hashlib.sha256(data).hexdigest(), hashlib.sha256(crlf).hexdigest())
        fake = [(0, "t", "a", "RENDER", core.canonical_json({"run_id": "r1", "html_path": ".gitattributes", "html_sha256": hashlib.sha256(crlf).hexdigest(),
                                                      "docx_path": ".gitattributes", "docx_sha256": hashlib.sha256(data).hexdigest()}), "", "", "")]
        bad, _ = mismatches(fake)
        self.assertEqual([b[1] for b in bad], ["html"])


if __name__ == "__main__":
    unittest.main()
