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


def describe(fact_id, row, files, pdfs, lookup, column=None):
    """The source of one fact as a dict of strings. `files` = {csv name: Path} (the allowlist), `pdfs` = {id: (path, expected sha)}, `lookup(fact_id)` = a fact row or None.
    `column` = the column to highlight when the caller knows it (a STAT fact); else 'limit' for a limit read from the limit column, else 'value'."""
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
        compare = cell
        kind = str(row.get("limit_kind") or "")
        if highlight == "limit" and kind and cell.startswith(kind + " "):    # the limit column reads 'NMT 0.50': the limit kind is a word in front of the number, nothing else is dropped
            compare = cell[len(kind) + 1:]
        equal = values_equal(compare, row.get("value_text")) if highlight in ("value", "limit") else None
        return {**base, "kind": "csv_row", "row": str(n), "header": list(header), "cells": [c for c in cells], "highlight": highlight,
                "highlight_index": str(header.index(highlight)), "cell_text": cell, "derived_from": derived_from,
                "cell_equals_fact": None if equal is None else ("true" if equal else "false")}
    if doc in pdfs:
        path, want = pdfs[doc]
        m = PAGE_LOC.match(loc)
        if not m:
            return {**base, "kind": "none", "reason": "the fact stores no page"}
        if not Path(path).is_file():
            raise EvidenceError(404, NO_SOURCE, "the source file is not there")
        if sha_of(path) != want:
            raise EvidenceError(409, SOURCE_CHANGED, "the source PDF has changed since it was recorded in SOURCES.md (sha256 differs)")
        return {**base, "kind": "pdf", "file_id": doc, "page": m.group(1), "box": parse_box(row.get("bbox"))}
    return {**base, "kind": "none", "reason": "this source is not on the list of files that can be shown"}
