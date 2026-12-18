"""The FastAPI app: read endpoints over the ledger and the saved run files, and POST /sign (Part 11 style e-signature) with GET /approval."""
import csv
import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, List, Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from psycopg.errors import UndefinedTable
from pydantic import BaseModel, Field, ValidationError

from ectd_engine.api import dossier, evidence, review, section_doc, signoff, users
from ectd_engine.ledger import core
from ectd_engine.ledger import export as ledger_export
from ectd_engine.ledger import run as ledger_run
from ectd_engine.summary import crosscheck as X

log = logging.getLogger("ectd_engine.api")
NOT_LOCAL_NOTE = "local demo, not a validated Part 11 system"
MAX_FAILS = 5                                   # T-088: this many wrong passwords ...
WINDOW = timedelta(minutes=15)                  # ... within this time lock the user for the same time
DEV_ORIGINS = ("http://127.0.0.1:5173", "http://localhost:5173")      # T-089: where `npm run dev` serves the page
_SAFE_ID =re.compile(r"^[A-Za-z0-9._-]{1,40}$")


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
    now: Optional[Callable[[], datetime]] = None       # tests set a clock; default = the real UTC time
    current_facts: Optional[Callable[[], Any]] = None  # T-090: the fact store as it is NOW (for the STALE chip state); tests set it, default = CSV + specification store
    spec_csv: Optional[Path] = None                    # T-092: the specification CSV the evidence panel may show (default data/specs/lek_spec.csv)
    evidence_pdfs: Optional[dict] = None               # T-092: {pdf id: (path, expected sha256)}; default = the guideline PDFs listed in SOURCES.md
    review_seed: Optional[Callable] = None             # T-099: (user_id, fact-set hash) -> seed for that user's planted values; default = an HMAC of both under the ledger key (fixed per user and fact set, not per run; secret)
    review_store: Optional[Any] = None               # T-095: the review sessions (server memory; holds the secret challenge tokens); default = a new review.ReviewStore()

    def clock(self):
        return self.now() if self.now else datetime.now(timezone.utc)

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


class DraftPart(BaseModel):
    """One piece of an edited block: plain text, or a fact chip. A chip is a pointer: fact_id only (T-091; section_doc.precheck_draft refuses any other field with 400)."""
    t: Literal["text", "chip"]
    text: Optional[str] = Field(default=None, max_length=section_doc.MAX_PART)
    fact_id: Optional[str] = Field(default=None, max_length=300)


class DraftBlock(BaseModel):
    id: str = Field(max_length=40)
    type: Literal["heading", "paragraph", "row"]
    parts: List[DraftPart] = Field(max_length=2000)


class DraftRequest(BaseModel):
    """Body of POST /sections/{run_id}/draft-text. dry_run=true only checks (the editor asks while you type); false also saves a new draft file."""
    blocks: List[DraftBlock] = Field(max_length=section_doc.MAX_BLOCKS)
    dry_run: bool = False


class ReviewStart(BaseModel):
    """Body of POST /review/{run_id}/session. T-096: the reviewer signs in (same password check and lock-out as /sign); the password is never stored, logged or echoed."""
    user_id: str = Field(max_length=40)
    password: str

    def __repr__(self):
        return f"ReviewStart(user_id={self.user_id!r}, password=***)"


class ReviewCall(BaseModel):
    """Body of the review calls that name one item. `typed` is only used by /blind."""
    session_id: str = Field(max_length=64)
    item_id: str = Field(max_length=400)
    typed: Optional[str] = Field(default=None, max_length=100)


class ReviewFinish(BaseModel):
    session_id: str = Field(max_length=64)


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


def safe_user(user_id):
    """The user id as written to the ledger: only a plain id is kept; anything else is replaced so a log line cannot be forged or flooded."""
    return user_id if _SAFE_ID.match(user_id or "") else "(invalid id)"


def lock_state(rows, user_id, now):
    """(locked_until or None, failures since the last lock/success inside the window) for one user, read from the ledger rows
    (SIGN_FAILED / SIGN_LOCKED / SIGNATURE), so a restart of the server forgets nothing."""
    start, locked_until = now - WINDOW, None
    fails = 0
    for r in rows:
        if r[3] not in (ledger_run.SIGN_FAILED, ledger_run.SIGN_LOCKED, "SIGNATURE"):
            continue
        body = core.parse_payload_strict(r[4])
        if not isinstance(body, dict) or body.get("user_id") != user_id:
            continue
        at = datetime.fromisoformat(r[1])
        if r[3] == "SIGNATURE":
            fails = 0                                      # a good signature clears the count
        elif r[3] == ledger_run.SIGN_LOCKED:
            fails = 0
            if at + WINDOW > now:
                locked_until = at + WINDOW
        elif at > start:
            fails += 1
    return locked_until, fails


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
    valid = [{"seq": str(e[0]), "user_id": e[4]["user_id"], "meaning": e[4].get("meaning"), "signed_at_utc": e[4].get("signed_at_utc")}
             for e in sigs if current and e[4].get("record_sha256") == current]       # T-088: only signatures for the CURRENT record
    stale = sum(1 for e in sigs if e[4].get("record_sha256") != current)
    if not res["ok"]:
        reason = "RUN_VERIFY_FAILED: " + (res["reason"] or "")
    elif not approvers:
        reason = "NO_APPROVE_SIGNATURE" if not stale else "NO_APPROVE_SIGNATURE_FOR_CURRENT_RECORD"
    else:
        reason = ""
    return {"run_id": run_id, "approved": res["ok"] and bool(approvers), "reason": reason or None, "record_sha256": current,
            "signatures": valid, "approvers": approvers, "approval_count": str(len(approvers)), "stale_signatures": str(stale), "verify": res, "note": NOT_LOCAL_NOTE}


def create_app(settings=None):
    """Build the app. `settings` points it at a database, key, anchor folder and repo root."""
    cfg = settings or Settings()
    app = FastAPI(title="eCTD Evidence Engine API", description=NOT_LOCAL_NOTE)
    _facts_cache = {}

    @app.middleware("http")
    async def mask_open_sessions(request: Request, call_next):
        """T-097: the ONE place that hides values. While a review is assigned or a session is open every answer (any route, also one added later) goes through review.mask_response;
        only the allow-list in review.SHOWS_VALUES is left alone. T-099: the hiding starts at the assignment (a REVIEW_ASSIGNED ledger row), with or without a session, and an answer that is
        not JSON, text/plain or text/csv is refused (a PDF or an image could hold the numbers). A local-demo protection, not access control."""
        shows = request.url.path.startswith(review.SHOWS_VALUES)
        failed = None if shows else await run_in_threadpool(sync_assignments)
        if failed:
            return JSONResponse({"detail": failed}, status_code=503)
        response = await call_next(request)
        ids, values, secret = store.hiding()
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if not values or shows:
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-type")}
        if body and not (kind == "application/json" or kind in ("text/plain", "text/csv")):
            return JSONResponse({"detail": "while a review is assigned, only JSON, text/plain and text/csv answers are given (the source routes excepted)"}, status_code=406)
        if not body:
            return Response(content=b"", status_code=response.status_code, headers=headers)
        if kind != "application/json":                                         # a text body: every hidden number inside becomes "[hidden]"
            text = review.mask_text(request.url.path, body.decode("utf-8", errors="replace"), ids, values, secret)
            return Response(content=text, status_code=response.status_code, headers=headers, media_type=kind)
        try:
            data = json.loads(body)
        except ValueError:
            return Response(content=body, status_code=response.status_code, headers=headers, media_type=kind)
        return JSONResponse(review.mask_response(request.url.path, data, ids, values, secret), status_code=response.status_code, headers=headers)

    app.add_middleware(CORSMiddleware, allow_origins=list(DEV_ORIGINS), allow_methods=["GET", "POST"], allow_headers=["Content-Type"])    # the Vite dev page only; POST is used by the editor's draft-text call (T-090)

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
            return {"run_id": run_id, "events": [{"seq": str(e[0]), "ts": e[1], "actor": e[2], "event_type": e[3], "payload": review.public_payload(e[3], clean(e[4]))} for e in evs],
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

    def run_doc(run_id):
        """(events, render dir, document) of one run for the section workspace."""
        conn = cfg.connect()
        try:
            evs = need_run(conn, run_id)
        finally:
            conn.close()
        render = render_of(evs)
        if render is None:
            raise HTTPException(404, f"run {run_id} has no RENDER event")
        rdir = (Path(cfg.root) / render["docx_path"]).parent
        if not (rdir / "M23.html").is_file():
            raise HTTPException(404, f"rendered html not found for run {run_id}")
        snapshot = fact_rows(run_id)
        try:
            current = cfg.current_facts() if cfg.current_facts else fact_rows(None)
        except Exception:                                  # the fact store of now cannot be read: no chip is called STALE
            current = None
        return evs, rdir, section_doc.build_doc(rdir, snapshot, current), snapshot, current

    @app.get("/sections/{run_id}/doc")
    def get_section_doc(run_id: str):
        evs, _rdir, doc, _snap, _cur = run_doc(run_id)
        gates = next((e[4].get("gates", {}) for e in reversed(evs) if e[3] == "VALIDATOR"), {})
        return {"run_id": run_id, "blocks": doc["blocks"],               # no value for a queue item while a session is open: the middleware does that (T-097)
                "checklist": {"gates": {g: s(v) for g, v in sorted(gates.items())}, "chips": doc["counts"]}, "note": NOT_LOCAL_NOTE}

    async def read_capped(request):
        """The body bytes, stopping as soon as they pass the size limit (413). Nothing is parsed or looked up before this."""
        too_big = HTTPException(413, f"a draft body may be at most {section_doc.MAX_BODY // 1024} KB")
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > section_doc.MAX_BODY:
            raise too_big
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > section_doc.MAX_BODY:
                raise too_big
        return bytes(body)

    @app.post("/sections/{run_id}/draft-text")
    async def post_draft_text(run_id: str, request: Request):
        raw = await read_capped(request)
        return await run_in_threadpool(handle_draft_text, run_id, raw)

    def draft_saved_row(run_id, saved):
        """T-107: every saved draft is a DRAFT_SAVED ledger row (sha256 of the text and of the blocks file). If the row cannot be written the answer is 500 and the sign gate blocks on the folder that has no row."""
        folder = Path(cfg.root) / saved
        try:
            body = {"run_id": run_id, "draft_path": saved, "draft_sha256": hashlib.sha256((folder / "draft_text.txt").read_bytes()).hexdigest(),
                    "blocks_sha256": hashlib.sha256((folder / "draft_text.json").read_bytes()).hexdigest()}
            conn = cfg.connect()
            try:
                core.append(conn, key(), "api", ledger_run.DRAFT_SAVED, body, cfg.table)
            finally:
                conn.close()
        except Exception:
            log.warning("draft %s of run %s was saved but its ledger row could not be written", saved, run_id, exc_info=True)
            raise HTTPException(500, "the draft was saved but could not be written to the ledger; it cannot be signed until it has a ledger row")

    def handle_draft_text(run_id, raw):
        too_deep = HTTPException(400, "the body is nested too deeply")      # T-092: a deeply nested body is a 400, never a 500
        try:
            data = json.loads(raw)
        except RecursionError:
            raise too_deep
        except ValueError:
            raise HTTPException(400, "the body is not valid JSON")
        try:
            section_doc.precheck_draft(data)
        except section_doc.DraftError as e:
            raise HTTPException(e.status, e.message)
        except RecursionError:
            raise too_deep
        try:
            req = DraftRequest.model_validate(data)
        except ValidationError as e:
            raise RequestValidationError(e.errors())
        except RecursionError:
            raise too_deep
        if not _SAFE_ID.match(run_id):
            raise HTTPException(400, "run id has characters that are not allowed")
        _evs, rdir, doc, snapshot, current = run_doc(run_id)
        trace = section_doc.read_trace(rdir)
        blocks = [{"id": b.id, "type": b.type, "parts": [p.model_dump(exclude_none=True) for p in b.parts]} for b in req.blocks]
        verdict = section_doc.check_draft(section_doc.chip_ids(doc["blocks"]), blocks)
        saved = None if req.dry_run else section_doc.save_draft(cfg.root, run_id, blocks, verdict)
        if saved:
            draft_saved_row(run_id, saved)
        return {"run_id": run_id, "dry_run": req.dry_run, "verdict": verdict["verdict"], "problems": verdict["problems"], "untraced": verdict["untraced"],
                "chip_removed": verdict["chip_removed"], "removed": verdict["removed"], "saved_folder": saved,
                "chips": section_doc.draft_chips(blocks, snapshot, current, section_doc.review_ids(doc["blocks"]), trace), "note": NOT_LOCAL_NOTE}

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
            raise HTTPException(404, f"no such fact: {fact_id[:64]}")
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

    def evidence_files():
        """The CSV files the panel may show, by the id the fact store holds (never a path from the client)."""
        from ectd_engine.specs import load as spec_load
        from ectd_engine.stability import facts as SF
        return {"finerenone_stability.csv": Path(cfg.csv_path or SF.DEFAULT_CSV), "lek_spec.csv": Path(cfg.spec_csv or spec_load.SPEC_CSV)}

    def evidence_pdfs():
        return cfg.evidence_pdfs if cfg.evidence_pdfs is not None else evidence.default_pdfs()

    @app.get("/evidence/{fact_id:path}")
    def get_evidence(fact_id: str, request: Request, run_id: Optional[str] = None):
        """T-092: where one fact comes from: the exact CSV row (cells + the highlighted column) or the PDF page (+ box if one is stored). SOURCE_CHANGED (409) if the file changed."""
        if set(request.query_params) - {"run_id"}:
            raise HTTPException(400, "only run_id is accepted; a file or path can not be asked for")
        if run_id is not None and not _SAFE_ID.match(run_id):
            raise HTTPException(400, "run id has characters that are not allowed")
        rows, column = fact_rows(run_id), None
        row = rows.get(fact_id)
        if row is None:                                    # a STAT fact: its source is the stability row it was picked from
            picked = evidence.resolve_stat(fact_id, rows)
            if picked is None:
                raise HTTPException(404, f"no such fact: {fact_id[:64]}")      # T-093: an unknown id is echoed for at most 64 characters
            row, column = picked
        try:
            from ectd_engine.summary import crosscheck as X
            stat = column and X._graph_fact(rows, fact_id)             # a STAT fact: the chip's value is the pick (or the time point), not the row's own value
            out = evidence.describe(fact_id, row, evidence_files(), evidence_pdfs(), rows.get, column, stat[0] if stat else None)
        except evidence.EvidenceError as e:
            raise HTTPException(e.status, detail={"code": e.code, "message": e.message})
        return {**out, "note": NOT_LOCAL_NOTE}

    @app.get("/evidence-file/{file_id}")
    def get_evidence_file(file_id: str):
        """T-092: the bytes of one allowlisted source PDF (for the PDF viewer), only if its sha256 is still the recorded one."""
        if not evidence.FILE_ID.match(file_id):
            raise HTTPException(400, "not a file id")
        found = evidence_pdfs().get(file_id)
        if found is None or not Path(found[0]).is_file():
            raise HTTPException(404, "no such source file")
        data = Path(found[0]).read_bytes()
        if hashlib.sha256(data).hexdigest() != found[1]:
            raise HTTPException(409, detail={"code": evidence.SOURCE_CHANGED, "message": "the source PDF has changed since it was recorded (sha256 differs)"})
        return Response(content=data, media_type="application/pdf")

    # ---------- T-095: the review queue (by exception, risk-ranked, blind entry, hidden challenge items) ----------
    store = cfg.review_store or review.ReviewStore()

    def review_run(run_id):
        if not _SAFE_ID.match(run_id):
            raise HTTPException(400, "run id has characters that are not allowed")

    def review_fail(e):
        return HTTPException(e.status, detail={"code": e.code, "message": e.message})

    def review_check(rows):
        """check_of for review.build_queue: the T-093 highlight check of one fact ('PASS' | 'CHECK_FAILED'), or None when the fact has no row to show."""
        def check_of(fid):
            row, column = rows.get(fid), None
            if row is None:
                picked = evidence.resolve_stat(fid, rows)
                if picked is None:
                    return None
                row, column = picked
            stat = column and X._graph_fact(rows, fid)
            return evidence.describe(fid, row, evidence_files(), evidence_pdfs(), rows.get, column, stat[0] if stat else None).get("check")
        return check_of

    def check_login(conn, k, user_id, password, what, run_id):
        """The sign-in check used by /sign and by a review session: lock-out first (even the right password is not looked at), then the scrypt password check.
        Returns the user's printed name. A wrong or unknown user = 401 and a SIGN_FAILED row; the 5th wrong try inside the window = 423 and a SIGN_LOCKED row. Nothing here stores or echoes the password."""
        uid = safe_user(user_id)
        now = cfg.clock()
        locked_until, fails = lock_state(core.fetch_rows(conn, cfg.table), uid, now)
        if locked_until:
            log.info("%s refused: user %s is locked", what, uid)
            raise HTTPException(423, f"user is locked until {locked_until.isoformat(timespec='seconds')} after too many wrong passwords")
        try:
            name = users.check_password(conn, user_id, password, cfg.users_table)
        except UndefinedTable:                                                  # T-099: no reviewer table yet: a clean 503 with the way out, never a 500
            log.warning("%s refused: the users table %s does not exist", what, cfg.users_table)
            raise HTTPException(503, f"the reviewer table '{cfg.users_table}' does not exist yet: create it by adding the first user "
                                     "(python -m ectd_engine.api adduser --user-id <id> --name <printed name>)")
        if name is None:
            stamp = now.isoformat(timespec="microseconds")
            core.append(conn, k, "api", ledger_run.SIGN_FAILED, {"user_id": uid, "reason": "BAD_USER_OR_PASSWORD", "attempt": fails + 1}, cfg.table, ts=stamp)
            log.info("%s refused: bad user or password (user %s, run %s)", what, uid, run_id)
            if fails + 1 >= MAX_FAILS:
                core.append(conn, k, "api", ledger_run.SIGN_LOCKED, {"user_id": uid, "reason": f"{MAX_FAILS}_FAILED_ATTEMPTS", "minutes": 15}, cfg.table, ts=stamp)
                raise HTTPException(423, "too many wrong passwords: user is locked for 15 minutes")
            raise HTTPException(401, "user id or password is wrong")
        return name

    def queue_for(run_id):
        """The review queue of a run as it is now."""
        _evs, _rdir, doc, snapshot, _cur = run_doc(run_id)
        return review.build_queue(doc["blocks"], snapshot, review_check(snapshot))

    class NoSnapshot(Exception):
        """The run has no graph snapshot: it has no value to show."""

    def hold_items_for(run_id):
        """T-102: what to hide for a run no finished PASS covers. Normally its review queue (an empty queue is fine: nothing to review, the page works). If the rendered HTML is gone but the
        snapshot is there, /facts and /sources still show values, so every fact of the snapshot is held (as a plain item with no traps). No snapshot = NoSnapshot. Any other error propagates (503)."""
        try:
            return queue_for(run_id), True
        except HTTPException as e:
            if e.status_code != 404:
                raise
        try:
            snapshot = fact_rows(run_id)
        except HTTPException as e:
            if e.status_code == 404:
                raise NoSnapshot(run_id)
            raise
        out = []
        for fid, row in sorted(snapshot.items()):
            g = X._graph_fact(snapshot, fid) if isinstance(row, dict) else None
            if g is not None and g[0] not in (None, ""):
                out.append({"item_id": fid, "fact_id": fid, "kind": "fact", "label": "", "unit": str(row.get("unit") or ""), "value": g[0], "truth": g[0], "siblings": [], "family": "",
                            "reasons": [], "risk": 0, "blind": False, "location": review.location_of(row), "limit_text": ""})
        return out, False                                                     # not final: built again on the next request (the HTML may come back)

    def seed_for(user_id, items):
        """T-099: the seed of a user's planted values = the user and the fact set (not the run id): a new run of the same facts shows the same traps."""
        fact_set = review.fact_set_hash(items)
        if cfg.review_seed:
            return cfg.review_seed(user_id, fact_set)
        return hmac.new(bytes(key()), f"review-seed|{user_id}|{fact_set}".encode("utf-8"), hashlib.sha256).digest()

    def sync_assignments():
        """Read the open assignments from the ledger and make the store hold the queue of each (so its values are hidden before any session). Returns None, or the reason if an open
        assignment's queue cannot be built: then nothing is served (fail closed), because the values could not be hidden."""
        try:
            conn = cfg.connect()
            try:
                rows = core.fetch_rows(conn, cfg.table)
            finally:
                conn.close()
        except Exception:                                                     # T-100: fail closed. If the ledger cannot be read nothing is known about what must be hidden, so nothing is served
            log.warning("review assignments could not be read from the ledger")
            return "the ledger cannot be read, so it is not known which values must be hidden: nothing is served until it can"
        try:
            opened = review.open_assignments(rows)
        except Exception:                                                     # T-102: a ledger row open_assignments cannot read = 503, never a 500 (and nothing is served: it is not known what must be hidden)
            log.warning("review assignments could not be worked out from the ledger rows", exc_info=True)
            return "the review assignments cannot be worked out from the ledger, so it is not known which values must be hidden: nothing is served until it can"
        store.release_assignments({a["assignment"] for a in opened})
        for a in opened:
            if store.held(a["assignment"]):
                continue
            try:
                items = queue_for(a["run_id"])
                store.hold_assignment(a["assignment"], a["run_id"], a["user_id"], items, seed_for(a["user_id"], items))
            except Exception:
                log.warning("a review is assigned but its queue could not be built")
                return "a review is assigned but its queue cannot be built, so its values cannot be hidden: nothing is served until it can"
        # T-100: a run's queue values are hidden from the moment the queue is built (not only from an assignment) until a finished review covers the run
        covered = {(review._body(r) or {}).get("run_id") for r in rows if r[3] == ledger_run.REVIEW_CHALLENGE_RESULT and (review._body(r) or {}).get("result") == "PASS"}          # T-102: only a PASS covers a run; after a FAIL the values stay hidden
        runs = list(dict.fromkeys((review._body(r) or {}).get("run_id") for r in rows if r[3] == "RENDER"))
        retired = {(review._body(r) or {}).get("run_id") for r in rows if r[3] == ledger_run.REVIEW_RETIRED}          # T-101: a retired run needs no finished review
        uncovered = {r for r in runs if r and r not in covered and r not in retired}
        store.release_queues(uncovered)
        for run_id in sorted(uncovered):
            if store.queue_known(run_id):
                continue
            try:
                held, final = hold_items_for(run_id)
                store.hold_queue(run_id, held, final)
            except NoSnapshot:                                                # T-102: no graph snapshot = no value is served on any route for this run, so there is nothing to hide; not remembered, looked at again next request
                continue
            except Exception:                                                 # T-101: fail closed, and never remember the failure: the next request builds the queue again; until it works nothing is served
                log.warning("the queue of run %s could not be built", run_id, exc_info=True)
                return "the review queue of a run cannot be built, so its values cannot be hidden: nothing is served until it can (retire the run to stop this)"
        return None

    def review_log(run_id, user_id, event_type, sid, payload):
        """One REVIEW_* ledger row. Every one carries `session_id` = the session's public reference (a hash), never the id that works as a key."""
        conn = cfg.connect()
        try:
            core.append(conn, key(), user_id, event_type, {"run_id": run_id, "session_id": review.public_ref(sid), **payload}, cfg.table)
        finally:
            conn.close()

    @app.post("/review/{run_id}/session")
    def post_review_session(run_id: str, req: ReviewStart):
        review_run(run_id)
        if not _SAFE_ID.match(req.user_id):
            raise HTTPException(400, "user id has characters that are not allowed")
        if len(req.password) > users.MAX_PASSWORD:                           # before any hashing
            raise HTTPException(400, f"password is longer than {users.MAX_PASSWORD} characters")
        conn = cfg.connect()
        try:
            check_login(conn, key(), req.user_id, req.password, "review start", run_id)      # T-096: an unregistered user or a wrong password = 401, lock-out as for /sign
            rows = core.fetch_rows(conn, cfg.table)
            try:
                mine = [a for a in review.open_assignments(rows) if a["run_id"] == run_id and a["user_id"] == req.user_id]
            except Exception:                                                 # T-102: an unreadable ledger row = 503, never a 500
                log.warning("review assignments could not be worked out from the ledger rows", exc_info=True)
                raise HTTPException(503, "the review assignments cannot be worked out from the ledger: try again later")
        finally:
            conn.close()
        if not mine:                                                          # T-099: a review needs an assignment; a finished one is used up and a retry needs a new one
            raise HTTPException(409, detail={"code": "NO_ASSIGNMENT", "message": "no review of this run is assigned to you (or it is already finished): ask an admin to assign one "
                                                                                "(python -m ectd_engine.api.review assign --run <run> --user <you>)"})
        aid = mine[-1]["assignment"]
        items = store.held_source(aid) or queue_for(run_id)                  # the queue the assignment was planned from
        sid = store.start(run_id, req.user_id, items, seed=seed_for(req.user_id, items), assignment=aid, prior=review.blind_history(rows, aid))          # T-099: the traps are fixed per user and fact set; only one session stays open
        review_log(run_id, req.user_id, ledger_run.REVIEW_SESSION_START, sid, {"count": len(items), "assignment": aid})
        log.info("review session started: run %s, %s items", run_id, len(items))
        return {"run_id": run_id, "session_id": sid, "session_ref": review.public_ref(sid), "items": store.public_items(sid, run_id), "count": str(len(items)), "note": NOT_LOCAL_NOTE}

    @app.get("/review/{run_id}/queue")
    def get_review_queue(run_id: str, session_id: str):
        review_run(run_id)
        try:
            items = store.public_items(session_id, run_id)
        except review.ReviewError as e:
            raise review_fail(e)
        return {"run_id": run_id, "items": items, "count": str(len(items)), "note": NOT_LOCAL_NOTE}

    @app.post("/review/{run_id}/blind")
    def post_review_blind(run_id: str, req: ReviewCall):
        review_run(run_id)
        if req.typed is None:
            raise HTTPException(400, "typed is required")
        try:
            sess = store.get(req.session_id, run_id)
            item = store._item(sess, req.item_id)
            if not item["fact_id"]:
                raise review.ReviewError(409, "NOT_BLIND", "this item is not a blind-entry item")
            g = X._graph_fact(fact_rows(run_id), item["fact_id"])
            if g is None:
                raise review.ReviewError(409, "NO_FACT", "the fact is not in the fact store of this run")
            match, left = store.blind(req.session_id, run_id, req.item_id, req.typed, g[0])
        except review.ReviewError as e:
            raise review_fail(e)
        review_log(run_id, sess["user_id"], ledger_run.REVIEW_BLIND, req.session_id, {"assignment": sess.get("assignment"), "fact_id": item["fact_id"], "match": match, "typed": req.typed.strip()[:100]})
        return {"match": match, "tries_left": str(left)}

    def decide(run_id, req, action, event_type):
        review_run(run_id)
        try:
            sess = store.get(req.session_id, run_id)
            item = store.decide(req.session_id, run_id, req.item_id, action)
        except review.ReviewError as e:
            raise review_fail(e)
        review_log(run_id, sess["user_id"], event_type, req.session_id, {"item_id": item["item_id"], "fact_id": item["fact_id"]})
        return {"decided": action}

    @app.post("/review/{run_id}/accept")
    def post_review_accept(run_id: str, req: ReviewCall):
        return decide(run_id, req, "accept", ledger_run.REVIEW_ACCEPT)

    @app.post("/review/{run_id}/reject")
    def post_review_reject(run_id: str, req: ReviewCall):
        return decide(run_id, req, "reject", ledger_run.REVIEW_REJECT)

    @app.post("/review/{run_id}/finish")
    def post_review_finish(run_id: str, req: ReviewFinish):
        review_run(run_id)
        try:
            sess = store.get(req.session_id, run_id)
            out = store.finish(req.session_id, run_id)
        except review.ReviewError as e:
            raise review_fail(e)
        review_log(run_id, sess["user_id"], ledger_run.REVIEW_CHALLENGE_RESULT, req.session_id,
                   {"assignment": sess.get("assignment"), "caught": int(out["caught"]), "total": int(out["total"]), "wrong": int(out["wrong"]), "normal": int(out["normal"]),
                    "misses": int(out["misses"]), "result": out["result"]})
        return {"result": out["result"]}                  # T-099: PASS or FAIL and nothing else; the counts are in the ledger row and the admin report (a reviewer who sees "2 of 3 caught" can find the traps by trying again)

    @app.get("/review/{run_id}/summary")
    def get_review_summary(run_id: str, session_id: str):
        review_run(run_id)
        try:
            return {"result": store.summary(session_id, run_id)["result"]}
        except review.ReviewError as e:
            raise review_fail(e)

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

    def sign_blockers(conn, k, run_id):
        """T-106: THE sign-off gate. Every reason a run cannot be signed right now, as [{code, message}]; empty = it may be signed. Worked out here, in Python, from the ledger and the run's files:
        the browser only shows this list, and anything a client says about it is ignored. A check that cannot be worked out is itself a reason (fail closed)."""
        out = []

        def add(code, message):
            out.append(signoff.reason(code, message))
        rows = core.fetch_rows(conn, cfg.table)
        evs = events_of(rows, run_id)
        render_ev = next((e for e in reversed(evs) if e[3] == "RENDER"), None)
        if render_ev is None:
            add(signoff.NO_RENDER, f"run {run_id} has no RENDER event: nothing to sign")
            return out
        render = render_ev[4]
        res = ledger_run.verify_run(conn, k, run_id, cfg.table, cfg.anchors_dir, base=cfg.root)
        if not res.ok:                                                       # a failed, unfinished or changed run (RUN_INCOMPLETE, GRAPH_MISMATCH, RENDER_MISMATCH ...)
            add(signoff.RUN_VERIFY_FAILED, f"run does not verify: {res.reason}: {res.message}")
        docx = Path(cfg.root) / render["docx_path"]
        if not docx.is_file() or ledger_run.sha_file(docx) != render["docx_sha256"]:
            add(signoff.DOCX_CHANGED, "the docx on disk no longer has the recorded sha256 (edited or missing)")
        if signoff.is_retired(rows, run_id):
            add(signoff.RUN_RETIRED, "this run is retired: it is given up and cannot be signed")
        try:
            _evs, rdir, doc, snapshot, current = run_doc(run_id)
        except HTTPException as e:
            add(signoff.CHECKS_UNREADABLE, f"the section document of this run cannot be read, so its checks cannot be worked out: {e.detail}")
            return out
        except Exception:
            log.warning("sign gate: the section document of run %s could not be built", run_id, exc_info=True)
            add(signoff.CHECKS_UNREADABLE, "the section document of this run cannot be built, so its checks cannot be worked out")
            return out
        states = signoff.chip_counts(doc["blocks"])
        saved = signoff.draft_rows(rows, run_id)                             # T-107: drafts are ledger rows; "newer" is chain order, not a file time
        loose = signoff.unledgered_drafts(cfg.root, run_id, saved)
        if loose:
            add(signoff.DRAFT_NOT_IN_LEDGER, f"{len(loose)} saved draft folder(s) have no DRAFT_SAVED ledger row ({', '.join(loose)}): their place in time is unknown")
        newer = [r for r in saved if r[0] > render_ev[0]]
        if newer:
            add(signoff.DRAFT_NEWER, "a draft was saved after the docx was rendered: the docx is not the newest text")
            try:                                                             # the chips of that draft count too (this is where DRAFT_UNCHECKED comes from)
                nrow = signoff._body(newer[-1])
                newest = Path(cfg.root) / nrow["draft_path"] / "draft_text.json"
                if hashlib.sha256(newest.read_bytes()).hexdigest() != nrow["blocks_sha256"]:
                    raise ValueError("the draft file differs from the sha256 in its ledger row")
                blocks = json.loads(newest.read_text(encoding="utf-8"))["blocks"]
                for c in section_doc.draft_chips(blocks, snapshot, current, section_doc.review_ids(doc["blocks"]), section_doc.read_trace(rdir)):
                    states[c["state"]] += 1
            except Exception:
                log.warning("sign gate: the newest draft of run %s could not be read", run_id, exc_info=True)
                add(signoff.CHECKS_UNREADABLE, "the newest saved draft cannot be read, so its chips cannot be checked")
        for state in section_doc.STATES:
            if state != section_doc.VERIFIED and states[state]:
                add(signoff.CHIP_PREFIX + state, f"{states[state]} number(s) are {state}: only VERIFIED numbers can be signed")
        check_of, failed = review_check(snapshot), 0
        for fid in dict.fromkeys(section_doc.chip_ids(doc["blocks"])):
            try:
                verdict = check_of(fid)
            except Exception:                                                # a source that cannot be shown is not proof (the same rule as the review queue)
                verdict = evidence.CHECK_FAILED
            failed += verdict == evidence.CHECK_FAILED
        if failed:
            add(signoff.HIGHLIGHT_CHECK_FAILED, f"{failed} fact(s) have a highlight check that fails: the source cell does not say what the fact says")
        try:
            queue = review.build_queue(doc["blocks"], snapshot, check_of)
        except Exception:
            log.warning("sign gate: the review queue of run %s could not be built", run_id, exc_info=True)
            queue = None
            add(signoff.CHECKS_UNREADABLE, "the review queue of this run cannot be built, so it cannot be known whether a review is needed")
        if queue and not signoff.passed_review(rows, run_id):
            add(signoff.REVIEW_OPEN, f"{len(queue)} item(s) need a human review and no finished review of this run has the result PASS")
        return out

    @app.get("/sign-blockers/{run_id}")
    def get_sign_blockers(run_id: str):
        """T-106: why a run cannot be signed now (the list the Sign button shows). The same function /sign uses; `can_sign` is just 'the list is empty'."""
        if not _SAFE_ID.match(run_id):
            raise HTTPException(400, "run id has characters that are not allowed")
        conn = cfg.connect()
        try:
            evs = need_run(conn, run_id)
            blockers = sign_blockers(conn, key(), run_id)
        finally:
            conn.close()
        render = render_of(evs)
        return {"run_id": run_id, "can_sign": not blockers, "blockers": blockers, "record_sha256": render["docx_sha256"] if render else None,
                "meanings": list(ledger_run.SIGNATURE_MEANINGS), "note": NOT_LOCAL_NOTE}

    def make_export(led, run_id, user_id, docx_name, data, sig_row):
        """The signed export package export/<run_id>/ (docx + manifest.json) and its EXPORT ledger row. An existing folder is never touched. The signature is already in the ledger, so a failure here is
        reported in the answer (never raised): the signature stands and `verify --export` has nothing to prove for it."""
        try:
            manifest = ledger_export.build_manifest(run_id, sig_row, {docx_name: data})
            _folder, manifest_sha = ledger_export.write_export(cfg.root, run_id, {docx_name: data}, manifest)
        except FileExistsError:
            log.warning("export of run %s not written: the folder already exists (never overwritten)", run_id)
            return {"created": False, "reason": f"EXPORT_EXISTS: export/{run_id} is already there and is never overwritten"}
        except (OSError, core.LedgerError) as e:
            log.warning("export of run %s failed: %s", run_id, type(e).__name__)
            return {"created": False, "reason": f"EXPORT_FAILED: {type(e).__name__}"}
        try:
            row = led.export(user_id, f"export/{run_id}", manifest_sha, sig_row)
        except Exception as e:
            log.warning("export of run %s: the EXPORT ledger row failed: %s", run_id, type(e).__name__, exc_info=True)
            return {"created": False, "reason": f"EXPORT_ROW_FAILED: {type(e).__name__}"}
        return {"created": True, "folder": f"export/{run_id}", "manifest_sha256": manifest_sha, "ledger_seq": str(row[0])}

    @app.post("/sign")
    def post_sign(req: SignRequest):
        if req.meaning not in ledger_run.SIGNATURE_MEANINGS:
            log.info("sign refused: unknown meaning (run %s)", req.run_id)
            raise HTTPException(400, f"unknown meaning; allowed: {', '.join(ledger_run.SIGNATURE_MEANINGS)}")
        if len(req.password) > users.MAX_PASSWORD:                           # before any hashing
            raise HTTPException(400, f"password is longer than {users.MAX_PASSWORD} characters")
        if not _SAFE_ID.match(req.run_id):                                   # T-106: the run id becomes a folder name (export/<run_id>)
            raise HTTPException(400, "run id has characters that are not allowed")
        uid = safe_user(req.user_id)
        conn = cfg.connect()
        try:
            k = key()
            name = check_login(conn, k, req.user_id, req.password, "sign", req.run_id)      # every time: the password is re-checked on each signature
            evs = need_run(conn, req.run_id)
            render = render_of(evs)
            if render is None:
                raise HTTPException(409, f"run {req.run_id} has no RENDER event: nothing to sign")
            if req.record_sha256 != render["docx_sha256"]:
                log.info("sign refused: record hash is not the current docx (user %s, run %s)", uid, req.run_id)
                raise HTTPException(409, "record_sha256 is not the current docx sha256 of this run (older or edited file)")
            blockers = sign_blockers(conn, k, req.run_id)                    # T-106: the one gate; nothing the client sent says anything about it
            if blockers:
                codes = [b["code"] for b in blockers]
                if signoff.RUN_VERIFY_FAILED not in codes:                   # a run that does not verify gets no new row (T-088: nothing is appended for a failed run); every other refusal is logged
                    core.append(conn, k, "api", ledger_run.SIGN_BLOCKED, {"run_id": req.run_id, "user_id": uid, "meaning": req.meaning, "reasons": codes}, cfg.table)
                if signoff.RUN_VERIFY_FAILED in codes:                       # T-107: no ledger row is possible, so the API log is the only record of this refusal
                    log.warning("sign refused, NO ledger row (the run does not verify): %s (user %s, run %s); %s", ", ".join(codes), uid, req.run_id, " | ".join(b["message"] for b in blockers))
                else:
                    log.info("sign refused: %s (user %s, run %s)", ", ".join(codes), uid, req.run_id)
                raise HTTPException(409, detail={"code": "SIGN_BLOCKED", "message": f"not signed: {len(blockers)} reason(s): {', '.join(codes)}", "reasons": blockers})
            data = (Path(cfg.root) / render["docx_path"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != req.record_sha256:        # the bytes that will be exported are the bytes that were signed
                raise HTTPException(409, "the docx on disk no longer has this record_sha256 (edited or missing): nothing signed")
            led = ledger_run.RunLedger(conn, k, run_id=req.run_id, table=cfg.table, anchors_dir=cfg.anchors_dir)
            row = led.signature(req.user_id, name, req.meaning, req.record_sha256)
            log.info("signed: user %s run %s meaning %s ledger seq %s", req.user_id, req.run_id, req.meaning, row[0])
            export = make_export(led, req.run_id, req.user_id, Path(render["docx_path"]).name, data, row)
            return {"signed": True, "ledger_seq": str(row[0]), "run_id": req.run_id, "user_id": req.user_id, "printed_name": name, "export": export,
                    "meaning": req.meaning, "record_sha256": req.record_sha256, "signed_at_utc": core.parse_payload_strict(row[4])["signed_at_utc"], "note": NOT_LOCAL_NOTE}
        finally:
            conn.close()

    @app.get("/dossier")
    def get_dossier():
        conn = cfg.connect()
        try:
            tree = dossier.build(conn, key(), cfg, approval_state, verify_result)
        finally:
            conn.close()
        return {"dossier": tree, "note": NOT_LOCAL_NOTE}

    @app.get("/approval/{run_id}")
    def get_approval(run_id: str):
        conn = cfg.connect()
        try:
            need_run(conn, run_id)
            return approval_state(conn, key(), run_id, cfg)
        finally:
            conn.close()

    return app
