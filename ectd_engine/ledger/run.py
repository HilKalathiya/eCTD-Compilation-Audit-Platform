"""Writes one run of the Checkpoint A chain into the ledger (hashes and counts only) and checks later that the run is complete and untouched."""
import hashlib
import os
import subprocess
from pathlib import Path

from ectd_engine.ledger import core

REPO_ROOT = core.REPO_ROOT
PROMPT_FILE = REPO_ROOT / "ectd_engine" / "summary" / "m23_prompt4.py"      # the frozen writer prompt
REQUIRED = ("RUN_START", "FACTS_LOADED", "GRAPH_WRITTEN", "WRITER_CALL", "VALIDATOR", "RENDER", "CROSSCHECK", "RUN_END")
GATES = tuple("abcdefghi")

# Reason codes of `verify --run` (each planted case in tests/test_ledger_run.py has its own).
RUN_NOT_FOUND = "RUN_NOT_FOUND"
RUN_NOT_ENDED = "RUN_NOT_ENDED"
RUN_END_DUPLICATE = "RUN_END_DUPLICATE"
RUN_INCOMPLETE = "RUN_INCOMPLETE"
RUN_EVENT_MISSING = "RUN_EVENT_MISSING"
RUN_ORDER = "RUN_ORDER"
RUN_NOT_ANCHORED = "RUN_NOT_ANCHORED"
PROMPT_HASH_MISMATCH = "PROMPT_HASH_MISMATCH"
RENDER_MISMATCH = "RENDER_MISMATCH"


def sha_file(path):
    """SHA-256 of a file's bytes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sha_text(text):
    """SHA-256 of a text (UTF-8)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def code_commit():
    """The git commit of the code that ran ('unknown' if git is not available)."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=20)
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


MISSING = "MISSING"


def rel_path(path, base=None):
    """A file path as stored in the ledger: relative to `base` (default: the repo root), forward slashes, no drive letter or user folder."""
    base = Path(base or REPO_ROOT).resolve()
    try:
        return Path(path).resolve().relative_to(base).as_posix()
    except ValueError as e:
        raise core.LedgerError(f"{path} is not inside {base.name}; the ledger stores only paths relative to a base folder") from e


class RunLedger:
    """Signs one run into the ledger. Every event carries run_id. Payloads hold hashes and counts, never document text."""

    def __init__(self, conn, key, run_id=None, table=core.DEFAULT_TABLE, anchors_dir=None, actor="demo-script", base=None):
        self.conn, self.key, self.table, self.anchors_dir, self.actor = conn, key, table, anchors_dir, actor
        self.base = base                                    # paths in RENDER are stored relative to this (None = repo root)
        self.run_id = run_id or "run-" + os.urandom(6).hex()
        self.ended = False

    @classmethod
    def open(cls, run_id=None, key_file=None, table=core.DEFAULT_TABLE, anchors_dir=None, actor="demo-script", base=None):
        """Connect to the database and load the key. Raises if either is missing."""
        from ectd_engine.db import postgres
        conn = postgres.connect()
        try:
            key = core.load_key(key_file)
        except Exception:
            conn.close()
            raise
        return cls(conn, key, run_id, table, anchors_dir, actor, base)

    def close(self):
        self.conn.close()

    def event(self, event_type, payload, actor=None):
        """Append one event of this run."""
        body = dict(payload)
        body["run_id"] = self.run_id
        return core.append(self.conn, self.key, actor or self.actor, event_type, body, self.table)

    def anchor(self):
        """Pin the newest row in a write-once file (only if the whole chain verifies first)."""
        res = core.verify(self.conn, self.key, self.table, self.anchors_dir)
        if not res.ok:
            raise core.LedgerError(f"chain is not clean, not anchoring: seq {res.seq} {res.reason}: {res.message}")
        return core.write_anchor(core.fetch_rows(self.conn, self.table)[-1], self.key, self.anchors_dir)

    # ---- the events of the chain ----
    def run_start(self, csv_path, mode, model):
        """RUN_START is written even if the input file is missing or unreadable (its hash is then "MISSING")."""
        if not csv_path:
            digest = "n/a"
        else:
            try:
                digest = sha_file(csv_path)
            except OSError:
                digest = MISSING
        self.event("RUN_START", {"code_commit": code_commit(), "input_csv_sha256": digest, "mode": mode, "model": model})

    def facts_loaded(self, rows):
        """Fact count + one hash over the sorted (fact id, value) pairs."""
        pairs = sorted((fid, str(r.get("value_text", ""))) for fid, r in rows.items())
        self.event("FACTS_LOADED", {"fact_count": len(pairs), "facts_sha256": sha_text("\n".join(f"{a}\t{b}" for a, b in pairs))})

    def graph_written(self, snapshot_path, nodes, edges):
        """nodes = facts in the graph snapshot; edges = slot-to-fact links of the writer units."""
        self.event("GRAPH_WRITTEN", {"nodes": nodes, "edges": edges, "graph_sha256": sha_file(snapshot_path)})

    def writer_calls(self, attempts, model):
        """One WRITER_CALL per asked draft: model, frozen prompt hash, draft hash, attempt number."""
        prompt = sha_file(PROMPT_FILE)
        for a in attempts:
            self.event("WRITER_CALL", {"model": "mock" if model == "mock" else model, "prompt_sha256": prompt, "messages_sha256": sha_text(repr(a.get("messages", ""))),
                                       "draft_sha256": sha_text(a.get("text") or ""), "attempt": a.get("draft", 0), "unit_id": a["unit_id"], "passed": bool(a.get("passed"))})

    def validator(self, attempts, accepted):
        """Gate names with pass/fail. A gate is 'fail' if it fired on the LAST draft of any unit; rejections_by_gate counts every draft it stopped."""
        last = {}
        for a in attempts:
            last[a["unit_id"]] = a
        final = {g for a in last.values() for g in a.get("gates", [])}
        counts = {}
        for a in attempts:
            for g in a.get("gates", []):
                counts[g] = counts.get(g, 0) + 1
        names = sorted(set(GATES) | set(counts))
        self.event("VALIDATOR", {"gates": {g: ("fail" if g in final else "pass") for g in names}, "rejections_by_gate": counts, "drafts": len(attempts),
                                 "rejected_drafts": sum(1 for a in attempts if not a.get("passed")), "units": len(last), "accepted": bool(accepted)})

    def render(self, html, docx):
        self.event("RENDER", {"html_path": rel_path(html, self.base), "html_sha256": sha_file(html), "docx_path": rel_path(docx, self.base), "docx_sha256": sha_file(docx)})

    def crosscheck(self, passed, counts):
        """counts = dict of ints (checked/matched per format, traced n of total)."""
        self.event("CROSSCHECK", {"result": "PASS" if passed else "FAIL", **counts})

    def human_action(self, person, action, file_path, result):
        """A step a person did (for example the --check-docx run). Actor = the person's name. Anchored at once."""
        self.event("HUMAN_ACTION", {"action": action, "file_sha256": sha_file(file_path), "result": result}, actor=person)
        self.anchor()

    def end(self, status):
        """RUN_END, then an automatic anchor, so a finished run cannot lose its tail silently. Once only."""
        if self.ended:
            return
        self.ended = True
        self.event("RUN_END", {"status": status})
        self.anchor()


def verify_run(conn, key, run_id, table=core.DEFAULT_TABLE, anchors_dir=None, prompt_file=None, base=None):
    """Full chain verify, then the run: events present and in order, one RUN_END (COMPLETED), anchored, prompt hash = frozen file, files unchanged.
    RENDER paths are read from `base` (default: the repo root); old rows with absolute paths still work."""
    base = Path(base or REPO_ROOT)
    res = core.verify(conn, key, table, anchors_dir)
    if not res.ok:
        return res
    rows = core.fetch_rows(conn, table)
    events = []
    for r in rows:
        body = core.parse_payload_strict(r[4])
        if isinstance(body, dict) and body.get("run_id") == run_id:
            events.append((r[0], r[3], body))
    n = len(rows)

    def bad(seq, reason, message):
        return core.Result(False, seq, reason, message, n)
    if not events:
        return bad(None, RUN_NOT_FOUND, f"no events for run {run_id}")
    ends = [e for e in events if e[1] == "RUN_END"]
    if not ends:
        return bad(events[-1][0], RUN_NOT_ENDED, f"run {run_id} has no RUN_END (killed, or its tail was removed)")
    if len(ends) > 1:
        return bad(ends[1][0], RUN_END_DUPLICATE, f"run {run_id} has {len(ends)} RUN_END rows; exactly one is allowed")
    if ends[0][2].get("status") != "COMPLETED":
        return bad(ends[0][0], RUN_INCOMPLETE, f"run {run_id} is incomplete: it ended with status {ends[0][2].get('status')}")
    seen = {e[1] for e in events}
    for name in REQUIRED:
        if name not in seen:
            return bad(ends[0][0], RUN_EVENT_MISSING, f"run {run_id} has no {name} event")
    order = []
    for _, kind, _ in events:
        if kind != "HUMAN_ACTION" and (not order or order[-1] != kind or kind != "WRITER_CALL"):
            order.append(kind)
    if tuple(order) != REQUIRED:
        return bad(None, RUN_ORDER, f"run {run_id} events are not in the required order: {' > '.join(order)}")
    if not any(a[0] >= ends[0][0] for a in core.read_anchors(anchors_dir)):
        return bad(ends[0][0], RUN_NOT_ANCHORED, f"run {run_id}: no anchor pins RUN_END (seq {ends[0][0]}) or a later row")
    frozen = sha_file(prompt_file or PROMPT_FILE)
    for seq, kind, body in events:
        if kind == "WRITER_CALL" and body.get("prompt_sha256") != frozen:
            return bad(seq, PROMPT_HASH_MISMATCH, "WRITER_CALL prompt hash is not the hash of the frozen prompt file")
    render = next(e for e in events if e[1] == "RENDER")
    for kind in ("html", "docx"):
        path = base / render[2][f"{kind}_path"]            # an old absolute path stays absolute here
        if not path.is_file():
            return bad(render[0], RENDER_MISMATCH, f"RENDER {kind} file is missing: {path}")
        if sha_file(path) != render[2][f"{kind}_sha256"]:
            return bad(render[0], RENDER_MISMATCH, f"RENDER {kind} file on disk no longer matches the hash written at run time: {path}")
    return core.Result(True, None, "", f"run {run_id} is complete: {len(events)} events, anchored, files unchanged", n, len(core.read_anchors(anchors_dir)))
