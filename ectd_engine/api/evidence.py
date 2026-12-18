"""Works out where a fact comes from (the exact CSV row, or the PDF page) for GET /evidence/{fact_id}; the source files come from a fixed allowlist by id, never from a path."""
import csv
import hashlib
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

SHA_IN_VERSION = re.compile(r"sha256:([0-9a-f]{12,64})")
ROW_LOC = re.compile(r"^row=(\d+)$")
PAGE_LOC = re.compile(r"^typed=page=(\d+)$")
FILE_ID = re.compile(r"^[A-Za-z0-9_]{1,40}$")        # an id of a PDF in the allowlist; a path can never match
BOX_KEYS = ("x0", "y0", "x1", "y1")
SOURCE_CHANGED, NO_SOURCE = "SOURCE_CHANGED", "NO_SOURCE"


class EvidenceError(Exception):
    """A source that cannot be shown. `status` is the HTTP code, `code` a short reason word; the message never repeats what the client sent."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def sha_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def default_pdfs():
    """{pdf id: (path, sha256 SOURCES.md records)} for the guideline PDFs the project holds (ids = ectd_engine.knowledge.chunk.DOCS)."""
    from ectd_engine.knowledge import chunk, cite
    out = {}
    for doc_id, name in chunk.DOCS.items():
        try:
            out[doc_id] = (chunk.ICH_DIR / name, cite.source_sha(doc_id))
        except cite.CitationRejected:
            continue
    return out


def parse_box(value):
    """A stored box 'x0,y0,x1,y1' -> {x0..y1: text}, or None. Nothing is ever made up: no stored box = None."""
    if not isinstance(value, str) or not value.strip():
        return None
    parts = [p.strip() for p in value.split(",")]
    if len(parts) != 4:
        return None
    try:
        nums = [Decimal(p) for p in parts]
    except InvalidOperation:
        return None
    if not all(n.is_finite() for n in nums):
        return None
    return dict(zip(BOX_KEYS, parts))


def read_csv_row(path, n, is_spec):
    """(header, cells of file line n) or None. Row numbers match the fact store: the header is line 1; the stability loader skips empty rows, the spec loader keeps their numbers."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        lines = list(csv.reader(fh))
    if not lines:
        return None
    body = lines[1:] if is_spec else [r for r in lines[1:] if r]
    index = n - 2
    return (lines[0], body[index]) if 0 <= index < len(body) else None


def values_equal(cell, value_text):
    """True/False when both are numbers; None when one is not (then nothing is claimed)."""
    try:
        return Decimal(cell.strip()) == Decimal(str(value_text).strip())
    except (InvalidOperation, AttributeError):
        return None


PASS, CHECK_FAILED = "PASS", "CHECK_FAILED"
LIMIT_WORDS = re.compile(r"^(NLT\.?|NMT\.?|not less than|not more than)\s+(.*)$", re.IGNORECASE)     # the ONLY words that may stand in front of a limit number (an allowlist)
WORD_DIRECTION = {"nlt": "min", "not less than": "min", "nmt": "max", "not more than": "max"}         # allowlist: limit word -> direction (a floor or a ceiling)
KIND_DIRECTION = {"NLT": "min", "NMT": "max"}                                                         # the fact's limit_kind -> direction
TEMP_CELL = re.compile(r"^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)C(?: ([A-Za-z]+))?$")                       # a storage condition such as "20-25C CRT" (whole cell, nothing left over); group 3 = the label
PLAIN_CONDITION = re.compile(r"^\d+(?:\.\d+)?C(?:/\d+(?:\.\d+)?%RH)?(?: ([A-Za-z]+))?$")                 # a storage condition that is not a range, such as "25C/60%RH" or "25C CRT"; group 1 = the label
TIME_CELL = re.compile(r"^([A-Za-z][A-Za-z ]*)\((\d+) min\)$")                                       # a dissolution attribute such as "Dissolution (15 min)": group 1 = the name, group 2 = the minutes
LIMIT_DIRECTION, ATTRIBUTE, CONDITION, CONDITION_ORDER, MISSING_FIELD = "LIMIT_DIRECTION", "ATTRIBUTE", "CONDITION", "CONDITION_ORDER", "MISSING_FIELD"


def check_highlight(highlight, cell, expected, fact_id, fact=None):
    """(PASS | CHECK_FAILED, reason): does the highlighted cell really say what the fact says? Never None: a cell that cannot be read is CHECK_FAILED.
    value cell = string-equal; limit cell = ONE allowlisted limit word whose direction equals the fact's limit_kind, then string-equal number;
    condition cell = whole-cell regex, low <= high, the label equals the fact's, then the right end; attribute cell = the name before "(" equals the fact's attribute, then the minutes.
    `fact` = the fact row (limit_kind / attribute / condition); None = only the value is compared. A failing reason starts with its code (LIMIT_DIRECTION, ATTRIBUTE, CONDITION, CONDITION_ORDER)."""
    cell, expected = (cell or "").strip(), (expected or "").strip()
    fact = fact if isinstance(fact, dict) else {}
    if not expected:
        return CHECK_FAILED, "the fact has no value to compare"
    if highlight == "value":
        got = cell
    elif highlight == "limit":
        m = LIMIT_WORDS.match(cell)
        kind = str(fact.get("limit_kind") or "").strip()
        if fact and not kind:                                      # T-095: a fact row that does not say if its limit is a floor or a ceiling cannot be checked: fail closed
            return CHECK_FAILED, f"{MISSING_FIELD}: the fact has no limit_kind, so the cell's limit word cannot be compared"
        if kind:
            want = KIND_DIRECTION.get(kind.upper())
            said = WORD_DIRECTION.get(m.group(1).lower().rstrip(".")) if m else None
            if want is None or said != want:
                return CHECK_FAILED, f"{LIMIT_DIRECTION}: the cell's limit word points {said or 'nowhere'}, the fact's limit_kind {kind} means {want or 'an unknown direction'}"
        got = m.group(2).strip() if m else cell
    elif highlight == "condition":
        m = TEMP_CELL.match(cell)
        end = fact_id.split("|")[-2] if fact_id.count("|") >= 2 else ""
        if not m or end not in ("storage_low", "storage_high"):
            return CHECK_FAILED, "the condition cell cannot be read as a temperature range"
        if Decimal(m.group(1)) > Decimal(m.group(2)):
            return CHECK_FAILED, f"{CONDITION_ORDER}: the range in the cell runs from a higher to a lower temperature"
        stored_condition = str(fact.get("condition") or "").strip() or (fact_id.split("|")[1] if fact and fact_id.count("|") >= 3 else "")      # the fact's own condition, else the one inside its id
        if fact and not stored_condition:                          # T-095: no condition at all for the fact: fail closed
            return CHECK_FAILED, f"{MISSING_FIELD}: the fact has no condition, so the cell's condition label cannot be compared"
        fm = TEMP_CELL.match(stored_condition)
        label = ""
        if fact and fm:
            label = fm.group(3) or ""                                # a range such as "20-25C CRT" or "20-25C" (T-098: no label on the fact side is compared too: the cell must have none either)
        elif fact:
            plain = PLAIN_CONDITION.match(stored_condition)          # T-097: a condition that is not a range ("25C/60%RH") still has a label (here none) that the cell must agree with
            if not plain:
                return CHECK_FAILED, f"{MISSING_FIELD}: the fact's condition cannot be read, so the cell's condition label cannot be compared"
            label = plain.group(1) or ""
        if fact and (m.group(3) or "") != label:                      # no fact row given: only the cell is parsed
            return CHECK_FAILED, f"{CONDITION}: the cell says {m.group(3) or 'no condition word'}, the fact's condition is {label or 'without a condition word'}"
        got = m.group(1 if end == "storage_low" else 2)
    elif highlight == "attribute":
        m = TIME_CELL.match(cell)
        if not m:
            return CHECK_FAILED, "the attribute cell cannot be read as a time point"
        if fact:
            stored = str(fact.get("attribute") or "").split("(")[0].strip()
            if m.group(1).strip() != stored:
                return CHECK_FAILED, f"{ATTRIBUTE}: the cell names {m.group(1).strip()!r}, the fact's attribute is {stored!r}"
        got = m.group(2)
    else:
        return CHECK_FAILED, "this column has no check"
    if got == expected:
        return PASS, "the cell says the fact's value"
    return CHECK_FAILED, "the cell says something other than the fact's value"


def check_csv_version(path, doc_version):
    """SOURCE_CHANGED when the file's sha256 does not start with the one in the fact's doc_version."""
    m = SHA_IN_VERSION.search(doc_version or "")
    if not m:
        raise EvidenceError(409, SOURCE_CHANGED, "the fact records no file hash, so the file cannot be shown as unchanged")
    if not sha_of(path).startswith(m.group(1)):
        raise EvidenceError(409, SOURCE_CHANGED, "the source file has changed since the fact was made (sha256 differs)")


def resolve_stat(fact_id, rows):
    """A STAT id (lowest / highest stored result of one condition x attribute, or a dissolution time point) has no row of its own:
    returns (the stability row it was taken from, the column to highlight) or None. The pick uses Decimal, the same rule as the cross-check."""
    from ectd_engine.summary import crosscheck as X
    if not fact_id.startswith(X.PREFIX + "STAT|"):
        return None
    try:
        cond, attr, which = fact_id[len(X.PREFIX + "STAT|"):].split("|")
    except ValueError:
        return None
    grp = [r for r in rows.values() if r.get("family") == "stability" and r.get("kind") == "demo" and r.get("condition") == cond and r.get("attribute") == attr]
    if not grp:
        return None
    if which == "timepoint":
        return grp[0], "attribute"
    if which not in ("min", "max"):
        return None
    return (min if which == "min" else max)(grp, key=lambda r: Decimal(r["value_text"])), "value"


def norm_label(text):
    """A condition / attribute label for comparing: no spaces, no degree sign, lower case. Equal after this = the same label (never a substring test)."""
    return re.sub(r"\s+", "", str(text or "").replace("\u00b0", "")).lower()


def check_labels(header, cells, fact):
    """(PASS | CHECK_FAILED, reason): the condition and attribute cells of the CSV row must name the fact's own condition and attribute (T-107).
    A column the file does not have, or a label the fact does not store, is not compared; a cell that differs after norm_label is CHECK_FAILED."""
    fact = fact if isinstance(fact, dict) else {}
    if fact.get("family") == "spec":                                  # a specification limit: its row is the spec file's own (its condition is a spec label, its attribute is named in the spec's style, "Dissolution (15 min)"); the limit check covers it
        return PASS, ""
    for column, code in (("condition", CONDITION), ("attribute", ATTRIBUTE)):
        want = str(fact.get(column) or "")
        if column in header and want.strip():
            i = header.index(column)
            cell = cells[i] if i < len(cells) else ""
            if norm_label(cell) != norm_label(want):
                return CHECK_FAILED, f"{code}: the row's {column} cell says {cell.strip()!r}, the fact's {column} is {want.strip()!r}"
    return PASS, ""


def describe(fact_id, row, files, pdfs, lookup, column=None, expected=None):
    """The source of one fact as a dict of strings. `files` = {csv name: Path} (the allowlist), `pdfs` = {id: (path, expected sha)}, `lookup(fact_id)` = a fact row or None.
    `column` = the column to highlight when the caller knows it (a STAT fact); else 'limit' for a limit read from the limit column, else 'value'.
    `expected` = the chip's value when it is not the row's own (a STAT fact); every csv_row / pdf answer carries `check` (PASS | CHECK_FAILED) and `check_reason`."""
    doc, loc, version = str(row.get("doc_id") or ""), str(row.get("locator") or ""), str(row.get("doc_version") or "")
    base = {"fact_id": fact_id, "file": doc, "doc_version": version, "locator": loc, "definition": str(row.get("definition") or "")}
    if doc in files:
        path, is_spec = Path(files[doc]), doc == "lek_spec.csv"
        shown, highlight, derived_from = row, column or ("limit" if str(row.get("basis")) == "csv limit column" else "value"), None
        if column:
            derived_from = str(row.get("fact_id") or "") or None
        m = ROW_LOC.match(loc)
        if not m and PAGE_LOC.match(loc) and str(row.get("derived")) == "yes":     # a value read from the condition text of another row: show that row, mark the condition
            parts = fact_id.split("|")
            parent_id = "|".join(parts[:-2] + ["expiry_period_proposed", parts[-1]]) if len(parts) >= 4 else ""
            parent = lookup(parent_id) if parent_id else None
            m = ROW_LOC.match(str(parent.get("locator") or "")) if parent else None
            if m:
                shown, highlight, derived_from = parent, "condition", parent_id
        if not m:
            return {**base, "kind": "none", "reason": "the fact has no row in its file (declared assumption)"}
        n = int(m.group(1))
        if n < 2:
            return {**base, "kind": "none", "reason": "the fact has no row in its file (declared assumption)"}
        if not path.is_file():
            raise EvidenceError(404, NO_SOURCE, "the source file is not there")
        check_csv_version(path, str(shown.get("doc_version") or ""))
        got = read_csv_row(path, n, is_spec)
        if got is None:
            raise EvidenceError(404, NO_SOURCE, "the source file has no such row")
        header, cells = got
        if highlight not in header:
            raise EvidenceError(404, NO_SOURCE, "the source file has no such column")
        cell = cells[header.index(highlight)] if header.index(highlight) < len(cells) else ""
        want = row.get("value_text") if expected is None else expected
        verdict, why = check_highlight(highlight, cell, str(want if want is not None else ""), fact_id, row)
        if verdict == PASS and highlight in ("value", "limit"):      # T-107: the number may match and still be the number of another condition or test
            verdict, why = check_labels(header, cells, row)
            if verdict == PASS:
                why = "the cell says the fact's value"
        equal = (verdict == PASS) if highlight in ("value", "limit") else None
        return {**base, "kind": "csv_row", "row": str(n), "header": list(header), "cells": [c for c in cells], "highlight": highlight,
                "highlight_index": str(header.index(highlight)), "cell_text": cell, "derived_from": derived_from,
                "cell_equals_fact": None if equal is None else ("true" if equal else "false"), "check": verdict, "check_reason": why}
    if doc in pdfs:
        path, want = pdfs[doc]
        m = PAGE_LOC.match(loc)
        if not m:
            return {**base, "kind": "none", "reason": "the fact stores no page"}
        if not Path(path).is_file():
            raise EvidenceError(404, NO_SOURCE, "the source file is not there")
        if sha_of(path) != want:
            raise EvidenceError(409, SOURCE_CHANGED, "the source PDF has changed since it was recorded in SOURCES.md (sha256 differs)")
        return {**base, "kind": "pdf", "file_id": doc, "page": m.group(1), "box": parse_box(row.get("bbox")), "check": PASS,
                "check_reason": "the PDF is the recorded file (sha256 equal) and the fact stores this page"}
    return {**base, "kind": "none", "reason": "this source is not on the list of files that can be shown"}
