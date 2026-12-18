"""Small helpers for the sign-off gate (T-106, T-107): reason codes, chip counting, retired and reviewed runs, saved drafts as ledger rows; the gate itself (sign_blockers) lives in app.py next to the run readers."""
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
DRAFT_NOT_IN_LEDGER = "DRAFT_NOT_IN_LEDGER"      # T-107: a saved draft folder with no DRAFT_SAVED row (an older draft, or a failed ledger write)
NO_RENDER = "NO_RENDER"
CHIP_PREFIX = "CHIP_"                      # CHIP_MISMATCH, CHIP_UNTRACED, CHIP_STALE, CHIP_DRAFT_UNCHECKED, CHIP_HUMAN_REVIEW: one reason per state that is not VERIFIED
ALL_CODES = (NO_RENDER, RUN_VERIFY_FAILED, DOCX_CHANGED, RUN_RETIRED, CHECKS_UNREADABLE, HIGHLIGHT_CHECK_FAILED, REVIEW_OPEN, DRAFT_NEWER, DRAFT_NOT_IN_LEDGER) + tuple(CHIP_PREFIX + s for s in section_doc.STATES if s != section_doc.VERIFIED)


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


def draft_rows(rows, run_id):
    """The DRAFT_SAVED ledger rows of the run, oldest first. Their place in the chain (seq), never a file time, says if a draft is newer than the RENDER (T-107)."""
    return [r for r in rows if r[3] == ledger_run.DRAFT_SAVED and (_body(r) or {}).get("run_id") == run_id]


def unledgered_drafts(root, run_id, saved_rows):
    """Draft folders on disk (drafts/<run_id>/edit_<n>) that no DRAFT_SAVED row names: their place in time is unknown, so the gate treats them as blockers (fail closed)."""
    base = Path(root) / "drafts" / run_id
    named = {(_body(r) or {}).get("draft_path") for r in saved_rows}
    found = []
    if base.is_dir():
        for p in sorted(base.iterdir()):
            if p.name.startswith("edit_") and p.is_dir() and f"drafts/{run_id}/{p.name}" not in named:
                found.append(p.name)
    return found
