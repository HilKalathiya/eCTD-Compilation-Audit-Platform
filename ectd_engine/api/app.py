"""The FastAPI app: read endpoints over the ledger and the saved run files, and POST /sign (Part 11 style e-signature) with GET /approval."""
import csv
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ectd_engine.api import users
from ectd_engine.ledger import core
from ectd_engine.ledger import run as ledger_run

log = logging.getLogger("ectd_engine.api")
NOT_LOCAL_NOTE = "local demo, not a validated Part 11 system"


@dataclass
class Settings:
    """Where the API reads and writes. Every field has a real default; tests point them at throw-away tables and folders."""
    conn_factory: Optional[Callable[[], Any]] = None
    table: str = core.DEFAULT_TABLE
    users_table: str = users.DEFAULT_USERS_TABLE
    anchors_dir: Optional[Path] = None
    key_file: Optional[str] = None
    root: Path = field(default_factory=lambda: core.REPO_ROOT)
    csv_path: Optional[Path] = None

    def connect(self):
        if self.conn_factory:
            return self.conn_factory()
        from ectd_engine.db import postgres
        return postgres.connect()


class SignRequest(BaseModel):
    """Body of POST /sign. The password is read once, checked, and never stored, logged or echoed."""
    run_id: str
    record_sha256: str
    meaning: str
    user_id: str
    password: str

    def __repr__(self):
        return f"SignRequest(run_id={self.run_id!r}, user_id={self.user_id!r}, meaning={self.meaning!r}, password=***)"


def s(value):
    """Every value leaves the API as a string (or null), never as a float."""
    return None if value is None else (value if isinstance(value, str) else str(value))


def clean(obj):
    """Turn a nested ledger payload into JSON-safe data: numbers become strings except ints/bools that are already exact."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, float):
        return str(obj)
    return obj


def events_of(rows, run_id):
    """[(seq, ts, actor, type, body)] of one run, in ledger order."""
    out = []
    for r in rows:
        body = core.parse_payload_strict(r[4])
        if isinstance(body, dict) and body.get("run_id") == run_id:
            out.append((r[0], r[1], r[2], r[3], body))
    return out


def render_of(events):
    """The newest RENDER event body of a run, or None."""
    found = [e for e in events if e[3] == "RENDER"]
    return found[-1][4] if found else None


def draft_dir(settings, render):
    """The run's draft folder, from the RENDER docx path (<run>/draft/render_n/M23.docx)."""
    return (Path(settings.root) / render["docx_path"]).parent.parent


def verify_result(conn, key, run_id, settings):
    """Chain verify plus the run checks, as a plain dict."""
    res = ledger_run.verify_run(conn, key, run_id, settings.table, settings.anchors_dir, base=settings.root)
    return {"ok": res.ok, "reason": res.reason or None, "seq": s(res.seq), "message": res.message, "rows": str(res.rows)}


def approval_state(conn, key, run_id, settings):
    """Approved only if verify --run passes AND at least one valid 'approve' signature names the CURRENT record hash (docx sha256 of RENDER).
    The same user signing twice counts once. Signatures for an older record hash are listed as stale and never count."""
    res = verify_result(conn, key, run_id, settings)
    evs = events_of(core.fetch_rows(conn, settings.table), run_id)
    render = render_of(evs)
    current = render["docx_sha256"] if render else None
    sigs = [e for e in evs if e[3] == "SIGNATURE"]
    fresh = [e for e in sigs if e[4].get("meaning") == "approve" and e[4].get("record_sha256") == current and current]
    approvers = sorted({e[4]["user_id"] for e in fresh})
    stale = sum(1 for e in sigs if e[4].get("record_sha256") != current)
    if not res["ok"]:
        reason = "RUN_VERIFY_FAILED: " + (res["reason"] or "")
    elif not approvers:
        reason = "NO_APPROVE_SIGNATURE" if not stale else "NO_APPROVE_SIGNATURE_FOR_CURRENT_RECORD"
    else:
        reason = ""
    return {"run_id": run_id, "approved": res["ok"] and bool(approvers), "reason": reason or None, "record_sha256": current,
            "approvers": approvers, "approval_count": str(len(approvers)), "stale_signatures": str(stale), "verify": res, "note": NOT_LOCAL_NOTE}


def create_app(settings=None):
    """Build the app. `settings` points it at a database, key, anchor folder and repo root."""
    cfg = settings or Settings()
    app = FastAPI(title="eCTD Evidence Engine API", description=NOT_LOCAL_NOTE)
    _facts_cache = {}

    @app.exception_handler(RequestValidationError)
    async def _bad_body(_request, exc):
        # The default 422 body echoes the whole input, which would send a password back. Only where/what, never the input.
        return JSONResponse(status_code=422, content={"detail": [{"loc": [str(x) for x in e["loc"]], "msg": e["msg"]} for e in exc.errors()]})

    def key():
        try:
            return core.load_key(cfg.key_file)
        except core.LedgerError as e:
            raise HTTPException(503, f"ledger key not available: {e}")

    def need_run(conn, run_id):
        evs = events_of(core.fetch_rows(conn, cfg.table), run_id)
        if not evs:
            raise HTTPException(404, f"no events for run {run_id}")
        return evs

    @app.get("/runs")
    def get_runs():
        conn = cfg.connect()
        try:
            order, info = [], {}
            for r in core.fetch_rows(conn, cfg.table):
                body = core.parse_payload_strict(r[4])
                rid = body.get("run_id") if isinstance(body, dict) else None
                if not rid:
                    continue
                if rid not in info:
                    info[rid] = {"run_id": rid, "started": r[1], "mode": None, "model": None, "status": "NOT_ENDED", "events": 0}
                    order.append(rid)
                it = info[rid]
                it["events"] += 1
                if r[3] == "RUN_START":
                    it["mode"], it["model"], it["started"] = body.get("mode"), body.get("model"), r[1]
                if r[3] == "RUN_END":
                    it["status"] = body.get("status")
            return {"runs": [{**info[i], "events": str(info[i]["events"])} for i in order]}
        finally:
            conn.close()

    @app.get("/runs/{run_id}")
    def get_run(run_id: str):
        conn = cfg.connect()
        try:
            evs = need_run(conn, run_id)
            return {"run_id": run_id, "events": [{"seq": str(e[0]), "ts": e[1], "actor": e[2], "event_type": e[3], "payload": clean(e[4])} for e in evs],
                    "verify": verify_result(conn, key(), run_id, cfg)}
        finally:
            conn.close()

    @app.get("/sections/{run_id}")
    def get_sections(run_id: str):
        conn = cfg.connect()
        try:
            render = render_of(need_run(conn, run_id))
        finally:
            conn.close()
        if render is None:
            raise HTTPException(404, f"run {run_id} has no RENDER event")
        path = draft_dir(cfg, render) / "attempts.jsonl"
        if not path.is_file():
            raise HTTPException(404, f"attempts file not found for run {run_id}")
        last, drafts = {}, {}
        for line in path.read_text(encoding="utf-8").splitlines():
            a = json.loads(line)
            if "unit_id" in a:
                last[a["unit_id"]] = a
                drafts[a["unit_id"]] = drafts.get(a["unit_id"], 0) + 1
        units = [{"unit_id": u, "status": "accepted" if a.get("passed") else "rejected", "drafts": str(drafts[u]), "gates_fired_on_last_draft": sorted(a.get("gates", []))}
                 for u, a in last.items()]
        return {"run_id": run_id, "units": units, "accepted": str(sum(1 for u in units if u["status"] == "accepted")),
                "rejected": str(sum(1 for u in units if u["status"] == "rejected"))}

    def fact_rows(run_id=None):
        """Fact rows from the saved snapshot of a run, or (no run) from the stability CSV and the specification store."""
        if run_id:
            conn = cfg.connect()
            try:
                render = render_of(need_run(conn, run_id))
            finally:
                conn.close()
            snap = draft_dir(cfg, render) / "graph_snapshot.json" if render else None
            if not snap or not snap.is_file():
                raise HTTPException(404, f"graph snapshot not found for run {run_id}")
            return json.loads(snap.read_text(encoding="utf-8"))
        if "base" not in _facts_cache:
            from ectd_engine.graph import summary_graph as G
            from ectd_engine.stability import facts as SF
            rows = dict(G.collect_spec())
            rows.update(G.collect_stability(cfg.csv_path or SF.DEFAULT_CSV))
            _facts_cache["base"] = rows
        return _facts_cache["base"]

    def find_fact(fact_id, run_id):
        row = fact_rows(run_id).get(fact_id)
        if row is None:
            raise HTTPException(404, f"no such fact: {fact_id}")
        return row

    @app.get("/facts/{fact_id:path}")
    def get_fact(fact_id: str, run_id: Optional[str] = None):
        return {"fact_id": fact_id, "fact": {k: s(v) for k, v in find_fact(fact_id, run_id).items()}}

    @app.get("/sources/{fact_id:path}")
    def get_source(fact_id: str, run_id: Optional[str] = None):
        row = find_fact(fact_id, run_id)
        loc, doc = s(row.get("locator")) or "", s(row.get("doc_id"))
        out = {"fact_id": fact_id, "file": doc, "doc_version": s(row.get("doc_version")), "locator": loc, "definition": s(row.get("definition"))}
        if loc.startswith("row=") and (doc or "").endswith(".csv"):
            n = int(loc[4:])
            from ectd_engine.stability import facts as SF
            path = Path(cfg.csv_path or SF.DEFAULT_CSV)
            with open(path, newline="", encoding="utf-8") as fh:
                cells = next((r for i, r in enumerate(csv.DictReader(fh), start=2) if i == n), None)
            out.update(kind="csv_row", row=str(n), cells=None if cells is None else {k: s(v) for k, v in cells.items()})
        elif s(row.get("page")):
            out.update(kind="pdf_page", page=s(row.get("page")))
        else:
            out.update(kind="unknown")
        return out

    @app.get("/verdicts/{run_id}")
    def get_verdicts(run_id: str):
        conn = cfg.connect()
        try:
            evs = need_run(conn, run_id)
            verify = verify_result(conn, key(), run_id, cfg)
        finally:
            conn.close()
        pick = lambda kind: next((clean(e[4]) for e in reversed(evs) if e[3] == kind), None)
        out = {"run_id": run_id, "validator": pick("VALIDATOR"), "crosscheck": pick("CROSSCHECK"), "verify": verify, "numbers": None}
        render = render_of(evs)
        cc = (Path(cfg.root) / render["docx_path"]).parent / "crosscheck.csv" if render else None
        if cc and cc.is_file():
            with open(cc, newline="", encoding="utf-8-sig") as fh:
                out["numbers"] = [{k: s(v) for k, v in r.items()} for r in csv.DictReader(fh)]
        return out

    @app.post("/sign")
    def post_sign(req: SignRequest):
        if req.meaning not in ledger_run.SIGNATURE_MEANINGS:
            log.info("sign refused: unknown meaning (run %s)", req.run_id)
            raise HTTPException(400, f"unknown meaning; allowed: {', '.join(ledger_run.SIGNATURE_MEANINGS)}")
        conn = cfg.connect()
        try:
            name = users.check_password(conn, req.user_id, req.password, cfg.users_table)
            if name is None:                                                 # every time: the password is re-checked on each signature
                log.info("sign refused: bad user or password (user %s, run %s)", req.user_id, req.run_id)
                raise HTTPException(401, "user id or password is wrong")
            evs = need_run(conn, req.run_id)
            render = render_of(evs)
            if render is None:
                raise HTTPException(409, f"run {req.run_id} has no RENDER event: nothing to sign")
            if req.record_sha256 != render["docx_sha256"]:
                log.info("sign refused: record hash is not the current docx (user %s, run %s)", req.user_id, req.run_id)
                raise HTTPException(409, "record_sha256 is not the current docx sha256 of this run (older or edited file)")
            k = key()
            chain = core.verify(conn, k, cfg.table, cfg.anchors_dir)
            if not chain.ok:
                raise HTTPException(409, f"ledger chain is not clean, not signing: {chain.reason}")
            led = ledger_run.RunLedger(conn, k, run_id=req.run_id, table=cfg.table, anchors_dir=cfg.anchors_dir)
            row = led.signature(req.user_id, name, req.meaning, req.record_sha256)
            log.info("signed: user %s run %s meaning %s ledger seq %s", req.user_id, req.run_id, req.meaning, row[0])
            return {"signed": True, "ledger_seq": str(row[0]), "run_id": req.run_id, "user_id": req.user_id, "printed_name": name,
                    "meaning": req.meaning, "record_sha256": req.record_sha256, "signed_at_utc": core.parse_payload_strict(row[4])["signed_at_utc"], "note": NOT_LOCAL_NOTE}
        finally:
            conn.close()

    @app.get("/approval/{run_id}")
    def get_approval(run_id: str):
        conn = cfg.connect()
        try:
            need_run(conn, run_id)
            return approval_state(conn, key(), run_id, cfg)
        finally:
            conn.close()

    return app
