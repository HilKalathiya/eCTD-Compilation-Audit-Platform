"""Writes one run of the Checkpoint A chain into the ledger (hashes and counts only) and checks later that the run is complete and untouched."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

from ectd_engine.ledger import core

REPO_ROOT = core.REPO_ROOT
PROMPT_FILE = REPO_ROOT / "ectd_engine" / "summary" / "m23_prompt4.py"      # the frozen writer prompt
REQUIRED = ("RUN_START", "FACTS_LOADED", "GRAPH_WRITTEN", "WRITER_CALL", "VALIDATOR", "RENDER", "CROSSCHECK", "RUN_END")
GATES = tuple("abcdefghi")
SIGNATURE_MEANINGS = ("author", "review", "approve")      # T-087: what a signature means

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
GRAPH_MISMATCH = "GRAPH_MISMATCH"               # T-088: graph_snapshot.json is missing or no longer has the hash written at run time
SIGN_FAILED = "SIGN_FAILED"                     # T-088: ledger event types for a refused password
SIGN_LOCKED = "SIGN_LOCKED"
DRAFT_SAVED = "DRAFT_SAVED"                     # T-107: an edited draft was saved (payload: run_id, draft_path, draft_sha256 of draft_text.txt, blocks_sha256 of draft_text.json); its place in the chain, not a file time, says if it is newer than the RENDER
SIGN_BLOCKED = "SIGN_BLOCKED"                  # T-106: /sign refused because a check is red (payload: run_id, user_id, meaning, reasons = list of reason codes)
EXPORT = "EXPORT"                               # T-106: the signed export package was written (payload: run_id, export_path, manifest_sha256, signature_seq, signature_entry_hash)
REVIEW_ACCEPT, REVIEW_REJECT, REVIEW_BLIND, REVIEW_CHALLENGE_RESULT = "REVIEW_ACCEPT", "REVIEW_REJECT", "REVIEW_BLIND", "REVIEW_CHALLENGE_RESULT"     # T-095: the review queue's events (they carry a run_id but are not steps of the run)
REVIEW_SESSION_START = "REVIEW_SESSION_START"       # T-096: a signed-in reviewer opened a session; every REVIEW_* row carries the session's public reference as `session_id`
REVIEW_ASSIGNED = "REVIEW_ASSIGNED"                 # T-099: an admin assigned one review of a run to a user (`python -m ectd_engine.api.review assign`); from here until the REVIEW_CHALLENGE_RESULT row that names its `assignment`, the API hides the queue values
REVIEW_RETIRED = "REVIEW_RETIRED"                   # T-101: an admin retired a run (`python -m ectd_engine.api.review retire --run R`): it no longer needs a finished review before its values may be shown
REVIEW_EVENTS = (REVIEW_ASSIGNED, REVIEW_SESSION_START, REVIEW_ACCEPT, REVIEW_REJECT, REVIEW_BLIND, REVIEW_CHALLENGE_RESULT, REVIEW_RETIRED)
TRACE_MISSING = "TRACE_MISSING"                # the run says it was traced but the TRACE row or trace.jsonl is gone
TRACE_MISMATCH = "TRACE_MISMATCH"               # trace.jsonl no longer has the hash written at run time
TRACE_COUNT_MISMATCH = "TRACE_COUNT_MISMATCH"   # hash fits but the span count (or writer-call span count) does not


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

    def __init__(self, conn, key, run_id=None, table=core.DEFAULT_TABLE, anchors_dir=None, actor="demo-script", base=None, trace_dir=None, lf="auto"):
        self.conn, self.key, self.table, self.anchors_dir, self.actor = conn, key, table, anchors_dir, actor
        self.base = base                                    # paths in RENDER are stored relative to this (None = repo root)
        self.run_id = run_id or "run-" + os.urandom(6).hex()
        self.ended = False
        self.tracer = None                                  # set when trace_dir is given: spans go to <trace_dir>/trace.jsonl (and Langfuse)
        self.trace_note = ""
        if trace_dir:
            from ectd_engine.tracing.tracer import RunTracer
            self.tracer = RunTracer(self.run_id, trace_dir, lf)

    @classmethod
    def open(cls, run_id=None, key_file=None, table=core.DEFAULT_TABLE, anchors_dir=None, actor="demo-script", base=None, trace_dir=None, lf="auto"):
        """Connect to the database and load the key. Raises if either is missing."""
        from ectd_engine.db import postgres
        conn = postgres.connect()
        try:
            key = core.load_key(key_file)
        except Exception:
            conn.close()
            raise
        return cls(conn, key, run_id, table, anchors_dir, actor, base, trace_dir, lf)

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
        body = {"code_commit": code_commit(), "input_csv_sha256": digest, "mode": mode, "model": model}
        if digest == MISSING:
            self.tracer = None                              # no input = no model call to trace; the run ends FAILED with RUN_START, RUN_END only
        if self.tracer:
            body["trace"] = "yes"                           # verify --run then requires a TRACE row that matches trace.jsonl
            self.tracer.describe(mode, model)
        self.event("RUN_START", body)

    def facts_loaded(self, rows):
        """Fact count + one hash over the sorted (fact id, value) pairs."""
        pairs = sorted((fid, str(r.get("value_text", ""))) for fid, r in rows.items())
        self.event("FACTS_LOADED", {"fact_count": len(pairs), "facts_sha256": sha_text("\n".join(f"{a}\t{b}" for a, b in pairs))})

    def graph_written(self, snapshot_path, nodes, edges):
        """nodes = facts in the graph snapshot; edges = slot-to-fact links of the writer units."""
        body = {"nodes": nodes, "edges": edges, "graph_sha256": sha_file(snapshot_path)}
        try:
            body["graph_path"] = rel_path(snapshot_path, self.base)       # T-088: so verify --run can re-hash the snapshot later
        except core.LedgerError:
            pass                                                        # outside the base folder: stays like the old rows (no path)
        self.event("GRAPH_WRITTEN", body)

    def writer_calls(self, attempts, model):
        """One WRITER_CALL per asked draft: model, frozen prompt hash, draft hash, attempt number."""
        prompt = sha_file(PROMPT_FILE)
        for a in attempts:
            body = {"model": "mock" if model == "mock" else model, "prompt_sha256": prompt, "messages_sha256": sha_text(repr(a.get("messages", ""))),
                    "draft_sha256": sha_text(a.get("text") or ""), "attempt": a.get("draft", 0), "unit_id": a["unit_id"], "passed": bool(a.get("passed"))}
            self.event("WRITER_CALL", body)
            if self.tracer:
                self.tracer.writer_call(body, a)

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

    def signature(self, user_id, printed_name, meaning, record_sha256, signed_at=None):
        """A Part 11 style e-signature (T-087): who (user id + printed name), when (UTC), what it means, and the exact file version (record sha256).
        Never holds a password or password hash. Written after RUN_END, then anchored at once, so the tail cannot be cut off silently."""
        if meaning not in SIGNATURE_MEANINGS:
            raise core.LedgerError(f"unknown signature meaning {meaning!r}; allowed: {', '.join(SIGNATURE_MEANINGS)}")
        body = {"user_id": user_id, "printed_name": printed_name, "meaning": meaning, "record_sha256": record_sha256,
                "signed_at_utc": signed_at or core._now()}
        row = self.event("SIGNATURE", body, actor=user_id)
        self.anchor()
        return row

    def export(self, user_id, export_path, manifest_sha256, signature_row):
        """T-106: the signed export package was written. The row names the manifest's sha256 and the SIGNATURE row (seq and entry hash) the manifest points at; anchored at once."""
        row = self.event(EXPORT, {"export_path": export_path, "manifest_sha256": manifest_sha256, "signature_seq": signature_row[0], "signature_entry_hash": signature_row[6]}, actor=user_id)
        self.anchor()
        return row

    def end(self, status):
        """RUN_END, then an automatic anchor, so a finished run cannot lose its tail silently. Once only."""
        if self.ended:
            return
        self.ended = True
        if self.tracer:                                     # the trace is saved and hashed BEFORE RUN_END, so RUN_END's anchor pins it too
            try:
                info = self.tracer.finish(status)
                self.trace_note = self.tracer.note
                self.event("TRACE", {"trace_path": rel_path(self.tracer.path, self.base), **info})
            except Exception as e:                          # RUN_END must still be written; verify --run then says TRACE_MISSING
                self.trace_note = f"trace NOT recorded: {type(e).__name__}: {e}"
        self.event("RUN_END", {"status": status})
        self.anchor()


def check_trace(base, trace_event, writer_events):
    """Recompute the saved trace: file there, hash equal, span count equal, one writer_call span per WRITER_CALL row. None = fine, else (reason, message)."""
    body = trace_event[2]
    path = Path(base) / body["trace_path"]
    if not path.is_file():
        return TRACE_MISSING, f"trace file is missing: {path}"
    data = path.read_bytes()
    lines = data.splitlines()
    if hashlib.sha256(data).hexdigest() != body["trace_sha256"]:
        return TRACE_MISMATCH, f"trace file no longer matches the hash written at run time (file has {len(lines)} spans, the ledger says {body['span_count']}): {path}"
    if len(lines) != body["span_count"]:
        return TRACE_COUNT_MISMATCH, f"trace file has {len(lines)} spans but the ledger says {body['span_count']}"
    writer_spans = sum(1 for ln in lines if json.loads(ln).get("name") == "writer_call")
    if writer_spans != writer_events:
        return TRACE_COUNT_MISMATCH, f"trace file has {writer_spans} writer_call spans but the ledger has {writer_events} WRITER_CALL rows"
    return None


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
        if kind not in ("HUMAN_ACTION", "SIGNATURE", SIGN_FAILED, SIGN_LOCKED, SIGN_BLOCKED, EXPORT, DRAFT_SAVED) + REVIEW_EVENTS and (not order or order[-1] != kind or kind != "WRITER_CALL"):
            order.append(kind)
    traces = [e for e in events if e[1] == "TRACE"]
    if len(traces) > 1 or (traces and order[-2:-1] != ["TRACE"]):    # at most one TRACE, right before RUN_END
        return bad(None, RUN_ORDER, f"run {run_id}: TRACE must appear once, right before RUN_END: {' > '.join(order)}")
    if traces:
        order.remove("TRACE")
    if tuple(order) != REQUIRED:
        return bad(None, RUN_ORDER, f"run {run_id} events are not in the required order: {' > '.join(order)}")
    traced = next(e for e in events if e[1] == "RUN_START")[2].get("trace") == "yes"
    if traced and not traces:
        return bad(ends[0][0], TRACE_MISSING, f"run {run_id} was started with tracing but has no TRACE row")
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
    graph = next((e for e in events if e[1] == "GRAPH_WRITTEN"), None)
    if graph:
        gp = graph[2].get("graph_path")
        gpath = base / gp if gp else (base / render[2]["docx_path"]).parent.parent / "graph_snapshot.json"     # old rows: next to the render folders
        if gp or gpath.is_file():                                      # an old row without a path whose file is not where we expect: skipped as before
            if not gpath.is_file():
                return bad(graph[0], GRAPH_MISMATCH, f"graph snapshot file is missing: {gpath}")
            if sha_file(gpath) != graph[2]["graph_sha256"]:
                return bad(graph[0], GRAPH_MISMATCH, f"graph snapshot on disk no longer matches the hash written at run time: {gpath}")
    if traces:
        problem = check_trace(base, traces[0], sum(1 for e in events if e[1] == "WRITER_CALL"))
        if problem:
            return bad(traces[0][0], problem[0], problem[1])
    return core.Result(True, None, "", f"run {run_id} is complete: {len(events)} events, anchored, files unchanged", n, len(core.read_anchors(anchors_dir)))
