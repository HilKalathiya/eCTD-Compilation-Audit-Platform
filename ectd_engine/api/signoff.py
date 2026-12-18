"""Small helpers for the sign-off gate (T-106): reason codes, chip counting, retired and reviewed runs, newest saved draft; the gate itself (sign_blockers) lives in app.py next to the run readers."""
from datetime import datetime, timezone
from pathlib import Path

from ectd_engine.api import section_doc
from ectd_engine.ledger import core
from ectd_engine.ledger import run as ledger_run

RUN_VERIFY_FAILED = "RUN_VERIFY_FAILED"
DOCX_CHANGED = "DOCX_CHANGED"
RUN_RETIRED = "RUN_RETIRED"
CHECKS_UNREADABLE = "CHECKS_UNREADABLE"
HIGHLIGHT_CHECK_FAILED = "HIGHLIGHT_CHECK_FAILED"
REVIEW_OPEN = "REVIEW_OPEN"
DRAFT_NEWER = "DRAFT_NEWER_THAN_DOCX"
NO_RENDER = "NO_RENDER"
CHIP_PREFIX = "CHIP_"                      # CHIP_MISMATCH, CHIP_UNTRACED, CHIP_STALE, CHIP_DRAFT_UNCHECKED, CHIP_HUMAN_REVIEW: one reason per state that is not VERIFIED
ALL_CODES = (NO_RENDER, RUN_VERIFY_FAILED, DOCX_CHANGED, RUN_RETIRED, CHECKS_UNREADABLE, HIGHLIGHT_CHECK_FAILED, REVIEW_OPEN, DRAFT_NEWER) + tuple(CHIP_PREFIX + s for s in section_doc.STATES if s != section_doc.VERIFIED)


def reason(code, message):
    return {"code": code, "message": message}


def chip_counts(doc_blocks):
    """{state: how many chips} over a section document's blocks (counting only; the states come from section_doc)."""
    counts = {s: 0 for s in section_doc.STATES}
    for b in doc_blocks:
        for c in b["content"]:
            if c["type"] == "chip":
                counts[c["state"]] += 1
    return counts


def _body(row):
    try:
        body = core.parse_payload_strict(row[4])
    except core.LedgerError:
        return None
    return body if isinstance(body, dict) else None


def is_retired(rows, run_id):
    return any(r[3] == ledger_run.REVIEW_RETIRED and (_body(r) or {}).get("run_id") == run_id for r in rows)


def passed_review(rows, run_id):
    """True if a finished review of the run has the result PASS (a FAIL never covers a run)."""
    return any(r[3] == ledger_run.REVIEW_CHALLENGE_RESULT and (_body(r) or {}).get("run_id") == run_id and (_body(r) or {}).get("result") == "PASS" for r in rows)


def newest_draft(root, run_id):
    """The newest saved draft file (drafts/<run_id>/edit_<n>/draft_text.json) or None."""
    base = Path(root) / "drafts" / run_id
    found = []
    if base.is_dir():
        for p in base.iterdir():
            n = p.name[5:] if p.name.startswith("edit_") else ""
            if n.isdigit() and (p / "draft_text.json").is_file():
                found.append((int(n), p / "draft_text.json"))
    return max(found)[1] if found else None


def newer_than(path, ts):
    """True if the file was last written after the ledger time `ts` (an ISO UTC string)."""
    when = datetime.fromtimestamp(Path(path).stat().st_mtime, timezone.utc)
    return when > datetime.fromisoformat(ts)
