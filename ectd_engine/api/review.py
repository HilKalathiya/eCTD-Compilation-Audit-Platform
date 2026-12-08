"""The review queue: which items need a human, how risky each is (an integer table), blind entry, and hidden challenge items. All logic is here; the web page only shows it."""
import hashlib
import random
import re
import secrets
import threading
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction

import argparse
import bisect
import json
import math
import sys

from ectd_engine.api import evidence
from ectd_engine.api.section_doc import VERIFIED, HUMAN_REVIEW
from ectd_engine.ledger import core
from ectd_engine.ledger import run as ledger_run
from ectd_engine.stability import facts as SF
from ectd_engine.summary import crosscheck as X

# The risk table: every reason an item is in the queue and what it adds to the item's risk (integers only; the risk of an item is the sum of its reasons).
RISK_TABLE = {
    "MISMATCH": 100,         # the chip shows another value than the fact store, or is not a fact of this run
    "UNTRACED": 90,          # a number with no fact id
    "OOS": 85,               # the value is outside its limit (out of specification)
    "CHECK_FAILED": 80,      # the source cell does not say what the fact says (or the source cannot be shown)
    "STALE": 70,             # the fact store now holds another value than the run used
    "HUMAN_REVIEW": 60,      # the number sits in the HUMAN REVIEW REQUIRED route
    "EXTRAPOLATED": 50,      # the fact is marked as extrapolated
    "DRAFT_UNCHECKED": 40,   # the cross-check did not trace it
    "NEAR_LIMIT": 30,        # the value is close to a limit (see NEAR_LIMIT_PERCENT)
}
BLIND_THRESHOLD = 80          # risk >= this: the reviewer types the value from the source and never sees the system's value
NEAR_LIMIT_PERCENT = 5        # two-sided limit: distance to a bound <= 5% of the spec width; one-sided: <= 5% of the bound
BAND_PERCENT = 10             # a planted wrong value with no spec range stays within this percent of the true value
MIN_SIBLINGS = 3              # fewer same-attribute values than this are not a distribution: the planted value then stays within BAND_PERCENT of the true one
MAX_STEPS = 50              # a planted wrong value is the true value moved by 1..MAX_STEPS units of its last decimal
CHALLENGES_PER_SESSION = 3    # hidden wrong values per review session
MIN_POOL = 4                  # T-100: fewer queue items than this in a group are not a picture of how that group's values sit (all the queue's items are used, and below that the group's own members)
BLIND_MAX_TRIES = 3           # wrong typed values per item and session before it is locked
MAX_SESSIONS = 500            # sessions kept in memory; the oldest goes first
CHIP_STATE_REASONS =("MISMATCH", "UNTRACED", "STALE", HUMAN_REVIEW, "DRAFT_UNCHECKED")


def public_ref(session_id):
    """The label of a session in the ledger and logs: a hash of the session id, not the id. The id works as a key to the session, so it is never written anywhere."""
    return "S-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]


class ReviewError(Exception):
    """A refused review call: `status` = HTTP code, `code` = reason word. The message never repeats an item id or a typed value."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------- the queue ----------

def limit_applies(fact_id, row):
    """A limit belongs to the attribute of its row. It is checked only for a fact that IS that attribute's result: not for a time point (the minutes of "Dissolution (15 min)"),
    not for a value read out of a condition text (derived = yes, e.g. a storage temperature)."""
    if str(fact_id or "").endswith("|timepoint"):
        return False
    return str((row or {}).get("derived") or "").lower() != "yes"


def limit_reasons(row, value_text, fact_id=""):
    """Reasons from the fact's limit: OOS (outside), NEAR_LIMIT (inside but close to a bound), CHECK_FAILED (a limit that cannot be read: fail closed). Decimal only.
    NEAR_LIMIT: two-sided limit = distance to a bound <= NEAR_LIMIT_PERCENT of the spec width (high - low); one-sided = <= NEAR_LIMIT_PERCENT of the bound."""
    text = str((row or {}).get("limit_text") or "").strip()
    if not text or not limit_applies(fact_id, row):
        return []
    try:
        limit = SF.parse_limit(text)
        value = Decimal(str(value_text).strip())
    except (ValueError, InvalidOperation):
        return ["CHECK_FAILED"]
    if limit is None:
        return []
    if SF.is_outside(value, limit):
        return ["OOS"]
    low, high = limit
    if low is not None and high is not None:
        near = min(abs(value - low), abs(value - high)) * 100 <= NEAR_LIMIT_PERCENT * (high - low)
    else:
        bound = low if low is not None else high
        near = bound != 0 and abs(value - bound) * 100 <= NEAR_LIMIT_PERCENT * abs(bound)
    return ["NEAR_LIMIT"] if near else []


def is_extrapolated(row):
    """A fact is extrapolated when its row says so (extrapolated = yes) or its definition/attribute names it. No such field exists in the stores today, so this is a marker, not a guess."""
    row = row or {}
    if str(row.get("extrapolated") or "").lower() == "yes":
        return True
    return "extrapolat" in (str(row.get("definition") or "") + " " + str(row.get("attribute") or "")).lower()


def source_row(snapshot, fact_id):
    """The stored row a fact comes from (a STAT fact: the row it was picked from), or None."""
    row = snapshot.get(fact_id)
    if row is None:
        picked = evidence.resolve_stat(fact_id, snapshot)
        row = picked[0] if picked else None
    return row


def location_of(row):
    """Where the reader finds the value: file, locator and page only. Never the value itself."""
    row = row or {}
    return {"file": str(row.get("doc_id") or ""), "locator": str(row.get("locator") or ""), "page": str(row.get("page") or "")}


def chip_keys(doc_blocks):
    """Every chip of the document with its item id: the fact id, or (a number with no fact id) "n:<block>:<k>". One rule for the queue and for the masking."""
    for block in doc_blocks:
        loose = 0
        for c in block["content"]:
            if c["type"] != "chip":
                continue
            if c["fact_id"]:
                yield c, c["fact_id"]
            else:
                yield c, f"n:{block['id']}:{loose}"
                loose += 1


# ---------- the one masking layer (T-097) ----------
# While a review session is open, EVERY JSON answer goes through mask_response (the app calls it in one middleware, never per route). Only the routes in SHOWS_VALUES
# may show a source value: /evidence and /sources are where a reviewer reads the source, /review is the review page itself (it shows exactly what the page needs).
SHOWS_VALUES = ("/evidence/", "/evidence-file/", "/sources/")          # T-098: /review/ is masked too (only the shown value of a non-blind item is left, see mask_response)
DERIVED_KEYS = frozenset({"value", "value_text", "month", "numbers", "text", "number", "v23", "v32_graph", "v32_saved", "typed"})      # fields that hold or repeat a value
# Which forms of a number the mask recognises. Each rule can be switched off ONLY by a test (to show the independent route walk notices): a number after "-" (a range, a minus sign),
# after "/", after "+" or "±", a JSON number (not a string), and the same number written with other trailing zeros (98.5 = 98.50).
MASK_RULES = {"dash": True, "slash": True, "plus": True, "json_number": True, "trailing_zero": True,
              "comma": True, "exponent": True, "keys": True, "glued": True}      # T-099: comma decimals (98,5), scientific notation (9.85e1), numbers used as dict keys, numbers glued to letters (mg98.5)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*(?:[eE][+-]?\d+)?")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")      # a date or time stamp: its parts are not values
_HEXISH = re.compile(r"^[0-9a-fA-F]{16,}$")                                                                      # a hash
_ID_TAIL = re.compile(r"[A-Za-z_]*\d")                                                                           # letters then a digit right after a number: part of a code, not a number
HIDDEN_TEXT = "[hidden]"


def _dec(tok):
    """The token as a Decimal, or None if it is not one (an absurd exponent, say)."""
    try:
        d = Decimal(tok)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _readings(raw, at):
    """(start, end, token) for every way a reader can read one matched number text: "98,5" is 98.5 (decimal comma) and also 98 and 5; "1,234" is 1234 too; "12,24,36" is three numbers;
    "9.85e1" is 98.5. `at` = where the match starts in the text. MASK_RULES["comma"] / ["exponent"] switch the extra readings off (only a test does that)."""
    exp = ""
    mant = raw
    m = re.search(r"[eE][+-]?\d+$", raw)
    if m:
        if not MASK_RULES["exponent"]:
            mant = raw[:m.start()]
        else:
            mant, exp = raw[:m.start()], m.group(0)
    if "," not in mant:
        return [(at, at + len(raw if exp or MASK_RULES["exponent"] else mant), mant + exp)]
    out, pos, parts = [], at, mant.split(",")
    for n, p in enumerate(parts):
        out.append((pos, pos + len(p), p + (exp if n == len(parts) - 1 else "")))
        pos += len(p) + 1
    if MASK_RULES["comma"]:
        whole = at + len(mant) + len(exp)
        if len(parts) == 2 and "." not in mant:
            out.append((at, whole, mant.replace(",", ".") + exp))                       # decimal comma: 98,5
        if "." not in mant and all(len(p) == 3 for p in parts[1:]):
            out.append((at, whole, mant.replace(",", "") + exp))                         # thousands comma: 1,234
    return out


def number_tokens(text):
    """(start, end, token, distinctive) for every number in `text` that a reader would take as a number: not inside a date, time or hash, not followed by letters and a digit ("3f9").
    Forms: 98.5, 98,5 (decimal comma), 9.85e1, 1,234. A number after "-", "/", "+" or "±" counts (ranges, minus signs, 98.5/99.1, 98.5+-0.4), if its MASK_RULES switch is on; after a letter and "-"
    ("run-1") a short whole number is an identifier, not a number. A number glued to letters before it ("P8", "M23" are codes) counts only if it is distinctive ("mg98.5", "x9.85e1").
    A token is distinctive when it has decimals, an exponent or 4+ digits: it is hidden wherever it stands."""
    flat = _STAMP.sub(lambda m: " " * len(m.group(0)), text)
    if _HEXISH.match(flat.strip()):
        return
    for m in _NUMBER.finditer(flat):
        i, j = m.span()
        raw = m.group(0)
        prev = flat[i - 1] if i else " "
        readings = _readings(raw, i)
        dist_any = any("." in t or "e" in t.lower() or len(t) >= 4 for _a, _b, t in readings)
        glued = prev.isalpha() or prev == "_"
        if prev == "." or prev.isdigit():
            continue
        if glued and not (MASK_RULES["glued"] and dist_any):
            continue
        if not dist_any and _ID_TAIL.match(flat, j):
            continue
        if prev == "-":
            if not MASK_RULES["dash"] or (i >= 2 and flat[i - 2].isalpha() and not dist_any):
                continue
        elif prev == "/" and not MASK_RULES["slash"]:
            continue
        elif prev in "+±" and not MASK_RULES["plus"]:
            continue
        for a, b, tok in readings:
            yield a, b, tok, ("." in tok or "e" in tok.lower() or len(tok) >= 4)


def loose_numbers(text):
    """Every number written anywhere in `text`, even glued to letters ("M23", "D36"), as Decimals (also 98,5 and 9.85e1). Used to ask: could a reader copy this value from a label, an id or a place?
    Stricter than number_tokens on purpose (a guess a reader might make counts), except that a date or time stamp is not a value."""
    out = set()
    for m in _NUMBER.finditer(_STAMP.sub(" ", str(text or ""))):
        for _a, _b, tok in _readings(m.group(0), 0):
            d = _dec(tok)
            if d is not None:
                out.add(d)
    return out


class _Hidden:
    """The numbers to hide as Decimals (equal numerically: 98.5 = 98.50) and as texts (used only when the trailing-zero rule is off), plus the ids that name a queue item."""

    def __init__(self, ids, values, keep_shown):
        self.ids, self.keep_shown = ids, keep_shown
        self.decimals = {d for v in values for _i, _j, tok, _d in number_tokens(str(v)) for d in [_dec(tok)] if d is not None}
        self.texts = {tok for v in values for _i, _j, tok, _d in number_tokens(str(v))}

    def _is_hidden(self, tok):
        if not MASK_RULES["trailing_zero"] and "e" not in tok.lower():          # (switched off by a test: only "98.50 = 98.5" stops working; an exponent form is still read as the number it is)
            return tok in self.texts
        d = _dec(tok)
        return d is not None and d in self.decimals

    def hits(self, text):
        return [(i, j, d) for i, j, tok, d in number_tokens(text) if self._is_hidden(tok)]

    def hit_number(self, node):
        return self._is_hidden(str(node))


def _scrub(node, hid, tied, key):
    if isinstance(node, dict):
        tied = tied or any(isinstance(x, str) and x in hid.ids for x in node.values())          # this object names a queue item: every value field in it (and below it) is derived from it
        keep = hid.keep_shown and node.get("blind") is False and "item_id" in node               # the review page's own item: the value it shows is the page's, not a leak
        out = {}
        for k, x in node.items():
            name = k
            if MASK_RULES["keys"] and isinstance(k, str) and k not in hid.ids and hid.hits(k) and _scrub(k, hid, tied, None) is None:      # a number used as a key ({"98.5": ...}) is renamed
                name = HIDDEN_TEXT
                while name in out or name in node:
                    name += "_"
            out[name] = x if keep and k == "value" else _scrub(x, hid, tied, k)
        return out
    if isinstance(node, list):
        return None if key in DERIVED_KEYS and tied else [_scrub(x, hid, tied, key) for x in node]
    if isinstance(node, bool) or node is None:
        return node
    if isinstance(node, str):
        if node in hid.ids:
            return node
        hits = hid.hits(node)
        if key in DERIVED_KEYS and (tied or hits):
            return None
        if not hits:
            return node
        if tied:                                                                                 # a number next to a queue item's id, in any field, is the item's own
            return None
        bare = node.strip()
        return node if len(hits) == 1 and not hits[0][2] and (hits[0][1] - hits[0][0]) == len(bare) else None      # a bare short whole number ("36" as a count or a sequence) is left outside value fields
    if key in DERIVED_KEYS and tied:
        return None
    return None if MASK_RULES["json_number"] and hid.hit_number(node) else node          # a JSON number


def mask_response(path, data, ids, values, secret=None):
    """The JSON answer of one call with every number of an open session's queue removed (null). `ids` = item and fact ids, `values` = every value of the open sessions' items (shown, chip and
    true), `secret` = only the ones a reviewer must not see (the true value of a blind or a planted item). Matching is by number, not by text: 98.5, 98.50, "95.0-98.5", "98.5/99.1", 98.5 as a JSON number.
    A leaf becomes null when it sits in a value field of an object that names a queue item, or is a number or a text that holds a hidden number (a bare short whole number outside a value field is kept).
    /review/ answers use `secret`, and the value shown for a non-blind item stays. No route is named here except the allow-list: a route added later is masked without a change."""
    review_page = path.startswith("/review/")
    use = secret if review_page and secret is not None else values
    if path.startswith(SHOWS_VALUES) or not use:
        return data
    return _scrub(data, _Hidden(ids, use, review_page), False, None)


def mask_text(path, text, ids, values, secret=None):
    """The same for a text/plain body: every hidden number is replaced by HIDDEN_TEXT."""
    use = secret if path.startswith("/review/") and secret is not None else values
    if path.startswith(SHOWS_VALUES) or not use:
        return text
    hid, out, last = _Hidden(ids, use, False), [], 0
    for i, j, _d in sorted(set(hid.hits(text))):              # readings of one number can overlap ("98,5": 98,5 and 98 and 5): the later one starts inside the earlier
        if i < last:
            if j > last:
                last = j
            continue
        out += [text[last:i], HIDDEN_TEXT]
        last = j
    return "".join(out) + text[last:]


def _centre_bin(x, sibs):
    """Which third of the siblings x sits in, counted by distance from their median: 0 = among the third closest to the median, 2 = among the third farthest (or beyond)."""
    ordered = sorted(sibs)
    n = len(ordered)
    med = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2
    dist = abs(x - med)
    return min(2, int(Fraction(sum(1 for s in sibs if abs(s - med) <= dist), n) * 3))


def _outside_shown(x, rest, hidden):
    """Is x below or above every sibling that the mask leaves visible (a sibling is hidden when its value is a queue value)? A group with nothing visible counts as all visible."""
    seen = [r for r in rest if r not in hidden] or rest
    return x < min(seen) or x > max(seen)


def profile_of(truth, sibling_texts, hidden=()):
    """How one queue item's true value sits among its siblings: (shape, ends in a digit no sibling ends in, third of the distance from the median or None for a value at an end, lies outside
    the siblings the mask leaves visible, how far a NEW value at an end lies from the nearest sibling or None). None when the shape is not usable (see shape_of)."""
    shape = shape_of(truth, sibling_texts)
    if shape is None:
        return None
    v = Decimal(str(truth).strip())
    unit = Decimal(1).scaleb(v.as_tuple().exponent)
    try:
        rest = [Decimal(str(t).strip()).quantize(unit, rounding=ROUND_HALF_UP) for t in sibling_texts]
    except InvalidOperation:
        return None
    gap = min(abs(v - r) for r in rest) if (shape[0] or shape[1]) and not shape[2] else None
    ordered = sorted(rest)
    n = len(ordered)
    med = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2
    return (shape, _last_digit(v, unit) not in {_last_digit(x, unit) for x in rest}, None, _outside_shown(v, rest, set(hidden)), gap, None, abs(v - med), min(abs(v - r) for r in rest))


def shape_of(truth, sibling_texts):
    """The shape of a value among the siblings: (at or below the lowest, at or above the highest, another fact already has this value). None if either is not a plain number or there are
    fewer than MIN_SIBLINGS siblings or they are all equal."""
    try:
        v = Decimal(str(truth).strip())
        rest = [Decimal(str(t).strip()) for t in sibling_texts]
    except ArithmeticError:
        return None
    if len(rest) < MIN_SIBLINGS or not v.is_finite() or not all(d.is_finite() for d in rest) or min(rest) == max(rest):
        return None
    return (v <= min(rest), v >= max(rest), v in rest)


def build_queue(doc_blocks, snapshot, check_of):
    """The items that need a human, riskiest first. `doc_blocks` = section_doc.build_doc()["blocks"]; `check_of(fact_id)` = "PASS" | "CHECK_FAILED" | None (no source).
    Empty when every chip is VERIFIED, every highlight passes and no value is out of or near a limit. Order: risk high to low, then item id (stable)."""
    found = {}
    for c, key in chip_keys(doc_blocks):
        fid = c["fact_id"]
        it = found.setdefault(key, {"item_id": key, "fact_id": fid, "kind": "fact" if fid else "number", "label": c["label"], "unit": c["unit"], "value": c["value"],
                                    "reasons": set(), "row": source_row(snapshot, fid) if fid else None})
        if c["state"] != VERIFIED:
            it["reasons"].add(c["state"])
    for it in found.values():
        fid = it["fact_id"]
        if not fid:
            continue
        try:
            if check_of(fid) == evidence.CHECK_FAILED:
                it["reasons"].add("CHECK_FAILED")
        except evidence.EvidenceError:
            it["reasons"].add("CHECK_FAILED")                  # a source that cannot be shown is not proof (fail closed)
        g = X._graph_fact(snapshot, fid)
        if g is not None:
            it["reasons"].update(limit_reasons(it["row"], g[0], fid))
        if is_extrapolated(it["row"]):
            it["reasons"].add("EXTRAPOLATED")
    def family_of(row):
        """Which values are comparable: the same attribute and unit, and the same kind of fact (a result is not a limit: 'NLT 80' is not a dissolution result)."""
        return (str(row.get("attribute") or ""), str(row.get("unit") or ""), str(row.get("family") or ""), str(row.get("limit_kind") or ""))

    by_attribute = {}                                                     # the sibling distribution: values of the same family, whatever the condition or month
    for fid, row in snapshot.items():
        if isinstance(row, dict) and row.get("attribute") and limit_applies(fid, row) and row.get("value_text") not in (None, ""):
            by_attribute.setdefault(family_of(row), []).append((fid, str(row["value_text"])))
    items = []
    for it in found.values():
        if not it["reasons"]:
            continue
        reasons = sorted(it["reasons"], key=lambda r: (-RISK_TABLE[r], r))
        risk = sum(RISK_TABLE[r] for r in reasons)
        row, fid = it["row"] or {}, it["fact_id"]
        sibs = [t for f, t in by_attribute.get(family_of(row), []) if f != fid] if fid and row.get("attribute") else []
        truth = X._graph_fact(snapshot, fid) if fid else None
        if sibs and truth:                                                    # T-100: the facts of the item's OWN source row are not siblings (that row holds the value itself, so for the smallest or largest result of a group it would show the true value as a repeat; a reader cannot tell which row an item came from)
            where = location_of(it["row"])
            if where["file"] and where["locator"]:                           # a row with no place is never "the same row" as another
                sibs = [t for f, t in by_attribute.get(family_of(row), []) if f != fid and not (isinstance(snapshot.get(f), dict) and location_of(snapshot[f]) == where)]
        items.append({"siblings": sibs, "family": "|".join(family_of(row)) if fid and row.get("attribute") else "", "truth": truth[0] if truth else None, "item_id": it["item_id"],  # siblings and truth: for the planted value and the masking only; never sent to the page
                      "fact_id": it["fact_id"], "kind": it["kind"], "label": it["label"], "unit": it["unit"], "value": it["value"],
                      "reasons": reasons, "risk": risk, "blind": bool(it["fact_id"]) and risk >= BLIND_THRESHOLD, "location": location_of(it["row"]),
                      "limit_text": str((it["row"] or {}).get("limit_text") or "") if limit_applies(it["fact_id"], it["row"]) else ""})      # limit_text: used only to keep a planted value in range; never sent to the page
    items.sort(key=lambda i: (-i["risk"], i["item_id"]))
    return items


# ---------- the planted wrong values ----------

def _digit_count(text):
    return sum(ch.isdigit() for ch in text)


def _last_digit(x, unit):
    return int(abs(x / unit).to_integral_value()) % 10


def _draw_like_siblings(v, sibs, bounds, unit, digits, rng, pool=None, page=(), hidden=(), only=None):
    """T-099: a wrong value with the structure a real member of the group has, so no property of the group tells it from a real value.
    The structure of a value x among the siblings S (the other facts of the group) = (x is at or below the lowest of S, x is at or above the highest, x is a value another fact already has).
    A true value that is alone at an end (a new lowest or highest) gets a planted value at the same end. Every other true value gets the structure of a member of the group, drawn as often as the
    group's members have it: inside the group (new or repeated) or tied at an end. (A true value that ties at an end cannot be matched: a planted value cannot be that very value, and a new value
    past that end would show itself.) If no value fits the drawn structure, another is drawn. A new value is placed
    like a real one: its rank among the siblings is uniform (every gap, and both ends, equally likely), its place inside a gap is uniform, and its last digit is one the siblings use.
    Never the true value, same sign and digit count, inside `bounds` (a spec limit) when given. None if nothing fits at all."""
    quant = []
    for d in sibs:
        try:
            quant.append(d.quantize(unit, rounding=ROUND_HALF_UP))
        except InvalidOperation:
            continue
    if not quant:
        return None
    quant.sort()
    seen = set(quant)
    lo_b, hi_b = bounds
    endings = {_last_digit(x, unit) for x in quant}
    steps = max(1, min(MAX_STEPS, int((quant[-1] - quant[0]) / unit / max(1, len(seen) - 1)))) if len(seen) > 1 else 1      # a typical gap, in units: how far past an end a new value may lie
    def structure(x):
        return (x <= quant[0], x >= quant[-1], x in seen)

    group = quant + [v]                                                      # the whole group, true value included: how often does each structure occur among its members?
    classes = Counter()
    for n, m in enumerate(group):
        rest = group[:n] + group[n + 1:]
        classes[(m <= min(rest), m >= max(rest), m in rest)] += 1

    lattice = 0                                                              # real series often sit on a grid (every value a multiple of 0.03, say): a value off the grid stands out
    for x in quant:
        lattice = math.gcd(lattice, int((x - quant[0]) / unit))
    lattice = max(lattice, 1)

    inner, outer = [], []                                                    # how far each NEW member lies from its nearest other member: inside the group, and past an end
    odd = 0                                                                  # how many members end in a digit no other member ends in
    for n, m in enumerate(group):
        rest = group[:n] + group[n + 1:]
        if m not in rest:
            (outer if (m < min(rest) or m > max(rest)) else inner).append(min(abs(m - r) for r in rest))
        if _last_digit(m, unit) not in {_last_digit(r, unit) for r in rest}:
            odd += 1
    unseen = set(range(10)) - endings
    spread = inner + outer

    def middle(x, others):                                                   # how far into its gap a value x lies (0 = next to a neighbour, 1/2 = exactly in the middle), others = the values around it
        below = [s for s in others if s < x]
        above = [s for s in others if s > x]
        return min(x - max(below), min(above) - x) / (min(above) - max(below)) if below and above else None

    placed = []                                                              # the same for every real member of the group that sits inside it
    for n, m in enumerate(group):
        rest = group[:n] + group[n + 1:]
        got = middle(m, rest) if m not in rest else None
        if got is not None:
            placed.append(got)
    cuts = sorted({sorted(placed)[len(placed) * k // 6] for k in range(1, 6)}) if len(placed) >= 8 else []
    theirs = Counter(bisect.bisect_right(cuts, d) for d in placed)
    reach = sorted(inner)                                                    # and how far (in value) a real inside member lies from its nearest other member
    stops = sorted({reach[len(reach) * k // 6] for k in range(1, 6)}) if len(reach) >= 8 else []
    theirs_far = Counter(bisect.bisect_right(stops, d) for d in reach)

    def fits(c, want_odd):
        return (c != v and c.is_signed() == v.is_signed() and (pool or _digit_count(format(c, "f")) == digits) and (lo_b is None or c >= lo_b) and (hi_b is None or c <= hi_b)
                and (_last_digit(c, unit) in unseen) == want_odd and int((c - quant[0]) / unit) % lattice == 0)

    shown_elsewhere = []                                                     # T-100: group values that another item of the queue shows (a repeat of one is a repeat the page can see)
    for x in page:
        try:
            shown_elsewhere.append(x.quantize(unit, rounding=ROUND_HALF_UP))
        except InvalidOperation:
            continue
    shown_elsewhere = [x for x in shown_elsewhere if x in seen]
    hidden_set = set(hidden)

    def propose(repeat, low, high):
        if repeat:                                                           # a real repeat is more likely for a value many facts already share: a value that n facts have is picked n + 1 times in n + 1... so weight n + 1
            if shown_elsewhere and Fraction(rng.randrange(1 << 30), 1 << 30) < (pool["page"] if pool else Fraction(2, 3)):      # a repeat is of a value the page shows for another item of the group as often as real repeats are
                return rng.choice(shown_elsewhere)
            return rng.choice([x for x in quant + sorted(seen) if x not in shown_elsewhere] or quant)
        if low is True and high is True:
            return None
        rank = 0 if low is True else len(quant) if high is True else rng.randint(1, len(quant) - 1) if len(quant) > 1 else None
        if rank is None:
            return None
        if rank == 0:
            return quant[0] - (rng.choice(pull) if pull else rng.randint(1, steps) * unit)
        if rank == len(quant):
            return quant[-1] + (rng.choice(pull) if pull else rng.randint(1, steps) * unit)
        room = int((quant[rank] - quant[rank - 1]) / unit) - 1
        return quant[rank - 1] + rng.randint(1, room) * unit if room >= 1 else None

    # Which structure the planted value gets (the card: a true value at an end gets a planted value at the same end; one inside the group stays inside).
    own = structure(v)
    pull = outer                                                             # how far past an end a new value goes: as far as a real value alone at the end does
    remaining = {}
    if pool:                                                                 # T-100: the shapes of the OTHER items of this very queue (what a reader sees next to the planted value): draw one as often as they have it
        remaining = {c: k for c, k in pool["shapes"].items() if k > 0 and not (c[0] and c[1])}      # (a draw that no value fits is dropped below: a true value that ties at an end cannot be matched by a tie)
        pull = pool["reach"] or outer or inner
    elif own[0] or own[1]:
        if own[2]:                                                           # tied at an end: a planted tie would be the true value itself, so a new value just past the same end (a small step, like a gap inside)
            remaining[(own[0], own[1], False)] = Fraction(1)
            pull = inner or outer
        else:                                                                # alone at an end: the same end, new or tied, as often as the group's members at that end are
            remaining = {c: Fraction(k) for c, k in classes.items() if c[:2] == own[:2]}
    else:                                                                    # inside: inside; it repeats a value as often as the group's members repeat one (the tied ones can only be repeats, so the inside ones repeat more)
        inside = classes[(False, False, True)] + classes[(False, False, False)]
        repeats = min(inside, sum(k for c, k in classes.items() if c[2]))
        remaining = {c: w for c, w in (((False, False, True), Fraction(repeats)), ((False, False, False), Fraction(inside - repeats))) if w > 0}
    scale = Fraction(sorted(spread)[len(spread) // 2]) if spread and sorted(spread)[len(spread) // 2] > 0 else Fraction(unit)          # a typical gap between neighbours: the yardstick for "as far as"
    if only is not None:                                                     # a probe: can a value of exactly this shape be made for this item?
        remaining = {only: Fraction(1)}
    while remaining:                                                       # draw a structure as often as the group's members have it; if no value fits it, draw another
        pick = Fraction(rng.randrange(1 << 30), 1 << 30) * sum(remaining.values())
        for want, w in remaining.items():
            if pick < w:
                break
            pick -= w
        if pool:                                                             # T-100: a new value ends in a digit nobody else ends in as often as the queue's own items do
            want_odd = bool(unseen) and not want[2] and Fraction(rng.randrange(1 << 30), 1 << 30) < pool["odd"]
        else:
            want_odd = bool(unseen) and not want[2] and rng.randrange(max(len(spread), 1)) < odd   # a new value ends in a digit nobody else ends in as often as a real member does
        found = []
        twins = [m for m in pool["mimic"] if m[0] == want] if pool else []
        if twins and want == (False, False, False):                         # a new value inside the group: look at every place on the grid and take the one that lies as far from the median and from its nearest sibling as a real item of the group does
            _s, aim_med, aim_near = rng.choice(twins)
            middle_of = quant[len(quant) // 2] if len(quant) % 2 else (quant[len(quant) // 2 - 1] + quant[len(quant) // 2]) / 2
            best, scored = None, []
            for k in range(lattice, int((quant[-1] - quant[0]) / unit), lattice):
                c = quant[0] + k * unit
                if c not in seen and fits(c, want_odd) and structure(c) == want:
                    scored.append((abs(abs(c - middle_of) - aim_med) + abs(min(abs(c - s) for s in seen) - aim_near), c))
            if scored:
                best = min(d for d, _c in scored)
                return format(rng.choice([c for d, c in scored if d == best]), "f")
        if twins and want == (False, False, True):                          # a repeated value inside the group: of the values another fact has, take the one that lies as far from the median as a real item of the group does
            _s, aim_med, _aim_near = rng.choice(twins)
            middle_of = quant[len(quant) // 2] if len(quant) % 2 else (quant[len(quant) // 2 - 1] + quant[len(quant) // 2]) / 2
            options = [c for c in sorted(seen) if fits(c, False) and structure(c) == want]
            shown_ones = [c for c in options if c in shown_elsewhere]
            if shown_ones and Fraction(rng.randrange(1 << 30), 1 << 30) < pool["page"]:
                options = shown_ones
            if options:
                off = [abs(abs(c - middle_of) - aim_med) for c in options]
                return format(rng.choice([c for c, d in zip(options, off) if d == min(off)]), "f")
        for _ in range(300):
            c = propose(want[2], want[0], want[1])
            if c is not None:
                c = c.quantize(unit, rounding=ROUND_HALF_UP)                 # always the decimals of the true value (a distance copied from an item with more decimals must not add any)
            if c is not None and fits(c, want_odd if not want[2] else False) and structure(c) == want:
                if not pool and (want[0] or want[1] or want[2] or not cuts):
                    return format(c, "f")
                found.append(c)
        if found:                                                            # keep one of the values found with the odds that give the real spread: distance to the nearest sibling, to the median, and whether /facts still shows a sibling beyond it
            if pool or want[2] or want[0] or want[1] or not cuts:
                weights = [Fraction(1)] * len(found)
            else:
                near = [middle(c, seen) for c in found]
                far = [min(abs(c - s) for s in seen) for c in found]
                mine = Counter(bisect.bisect_right(cuts, d) for d in near)
                mine_far = Counter(bisect.bisect_right(stops, d) for d in far)
                weights = [Fraction(theirs[bisect.bisect_right(cuts, d)], len(placed)) / Fraction(mine[bisect.bisect_right(cuts, d)], len(found))
                           * (Fraction(theirs_far[bisect.bisect_right(stops, e)], len(reach)) / Fraction(mine_far[bisect.bisect_right(stops, e)], len(found)) if stops else 1)
                           for d, e in zip(near, far)]
            if pool:
                like = [m for m in pool["mimic"] if m[0] == want]            # take one real item of the queue's group with this shape as the model: the planted value lies as far from the median and from its nearest sibling as that item does
                if like:
                    _s, aim_med, aim_near = rng.choice(like)
                    centre_of = quant[len(quant) // 2] if len(quant) % 2 else (quant[len(quant) // 2 - 1] + quant[len(quant) // 2]) / 2
                    weights = [w / (1 + Fraction(abs(abs(c - centre_of) - aim_med) + abs(min(abs(c - s) for s in seen) - aim_near)) / scale) ** 4 for w, c in zip(weights, found)]
                outs = pool["outside"][(want, True)]
                ins = pool["outside"][(want, False)]
                if outs + ins:
                    flags = [_outside_shown(c, quant, hidden_set) for c in found]
                    mine_o = Counter(flags)
                    weights = [w * (Fraction(outs, outs + ins) if f else Fraction(ins, outs + ins)) / Fraction(mine_o[f], len(found)) for w, f in zip(weights, flags)]
            if sum(weights) > 0:
                pick = Fraction(rng.randrange(1 << 30), 1 << 30) * sum(weights)
                for c, w in zip(found, weights):
                    if pick < w:
                        return format(c, "f")
                    pick -= w
                return format(found[-1], "f")
        del remaining[want]
    return None


def perturb(value_text, rng, limit_text="", siblings=(), pool=None, page=(), hidden=(), only=None):
    """A deliberately wrong version of a number that looks exactly like a real one, or None when there is no such value.
    Same decimals, same digit count, same sign (the unit is not touched: the page shows the item's own unit). The value moves by 1..MAX_STEPS units of its last decimal and stays
    plausible. First choice (T-099): a value with the structure a real member of its group has (see _draw_like_siblings), inside the spec range when it has one.
    If the siblings leave no room (none, or all equal), within BAND_PERCENT of the true value instead (a two-sided spec range replaces that band; a one-sided limit also keeps the value on its side).
    Never equal to the true value. No digit swap and no x10: those look odd, and a test of the eye for oddness is not a test of reading the source. Decimal only, never a float."""
    try:
        v = Decimal(str(value_text).strip())
    except InvalidOperation:
        return None
    if not v.is_finite() or v.as_tuple().exponent > 0:
        return None
    try:
        limit = SF.parse_limit(limit_text)
    except ValueError:
        limit = None
    sibs = []
    for t in siblings:
        try:
            d = Decimal(str(t).strip())
        except InvalidOperation:
            continue
        if d.is_finite():                                               # a sibling only gives the range; the planted value keeps the decimals of the true one
            sibs.append(d)
    width = abs(v) * BAND_PERCENT / 100
    unit = Decimal(1).scaleb(v.as_tuple().exponent)                     # one unit of the last decimal
    digits = _digit_count(str(value_text).strip())
    if len(sibs) >= MIN_SIBLINGS and any(d != v for d in sibs):
        drawn = _draw_like_siblings(v, sibs, (limit[0], limit[1]) if limit is not None else (None, None), unit, digits, rng, pool, page, hidden, only)
        if drawn is not None or only is not None:                       # (a probe never falls back to the band)
            return drawn
    for low, high in ((v - width, v + width),):
        if limit is not None:
            if limit[0] is not None and limit[1] is not None:
                low, high = limit                                       # the spec range replaces the 10% band
            else:
                low = max(low, limit[0]) if limit[0] is not None else low
                high = min(high, limit[1]) if limit[1] is not None else high
        options = []
        for k in range(1, MAX_STEPS + 1):
            for sign in (1, -1):
                c = v + sign * k * unit
                text = format(c, "f")
                if low <= c <= high and c.is_signed() == v.is_signed() and _digit_count(text) == digits and text != str(value_text).strip():
                    options.append(text)
        if options:
            return rng.choice(options)
    return None


# ---------- sessions (kept in memory on the server only) ----------

class ReviewStore:
    """Review sessions. The challenge tokens live ONLY here: no endpoint, ledger row or log line holds them."""

    def __init__(self, rng=None):
        self.rng = rng or random.SystemRandom()
        self._lock = threading.Lock()
        self._sessions = {}
        self._assigned = {}                                              # T-099: assignment id -> the plan of its queue (items, shown values, challenges), held while the assignment is open
        self._queued = {}                                                # T-100: run id -> the queue of a run that has no finished review yet: its values are hidden from the moment the queue is built
        self._unbuildable = set()                                        # T-100: runs whose queue could not be built and that no review is assigned to (nothing to hide that we can find)
        self._feasible = {}                                              # T-100: which shapes of planted value each queue item can take (found by trying once per item)
        self._attempts = {}                                              # T-100: assignment id -> {"tries": ..., "blind_ok": ...}: the blind entries count per assignment, not per session

    def _plan(self, items, seed):
        """The session rules applied to `items` (build_queue output): which items are planted and with what, which stay blind. Returns (items, shown, challenges). The same call with the same
        seed gives the same answer: the traps are fixed per user and fact set (T-099), made on the server from a secret, so a new session or a new run of the same facts shows the same traps.
        Without a seed (tests) the store's own random generator is used."""
        rng = self.rng if seed is None else random.Random(int.from_bytes(hashlib.sha256(seed if isinstance(seed, (bytes, bytearray)) else str(seed).encode("utf-8")).digest(), "big"))
        items = [dict(i) for i in items]                                 # this session's own copy: a blind flag may be switched off below
        fields = set()                                                   # every number a reader finds in a label, unit, place, id: a value found there can be copied without the source
        for i in items:
            for text in (i["label"], i["unit"], i["item_id"], i["fact_id"] or "", *i["location"].values()):
                fields |= loose_numbers(text)
        truth = lambda i: str(i.get("truth") or i["value"] or "")
        eligible = [i for i in items if i["fact_id"] and not i["blind"] and i["value"] and any(ch.isdigit() for ch in i["value"]) and not loose_numbers(truth(i)) & fields]
        shown, secret = {}, {}
        for i in items:
            shown[i["item_id"]] = None if i["blind"] else i["value"]
        def make_pool(profiles, onpage, feasible=None):
            """How the items of a group of this queue sit among their siblings (T-100), or None when there are too few of them. `feasible` = per item, the shapes a planted value can take for it."""
            if len(profiles) < MIN_POOL:
                return None
            shapes = [q[0] for q in profiles]
            target = {c: Decimal(k) / len(shapes) for c, k in Counter(shapes).items()}
            odds = dict(target)
            for _ in range(60):                                          # an item cannot take every shape (a tie at its own end would be its own value; a spec limit or the grid can rule one out): the others must show it more often. Fit the odds so that, over all the items of the group, each shape comes up as often as it really occurs
                got = {c: Decimal(0) for c in odds}
                for n, s in enumerate(shapes):
                    able = [c for c in odds if odds[c] > 0 and not (c == s and c[2] and (c[0] or c[1])) and (feasible is None or c in feasible[n])]
                    total = sum(odds[c] for c in able)
                    for c in able:
                        got[c] += odds[c] / total / len(shapes)
                odds = {c: (odds[c] * target[c] / got[c] if got[c] > 0 else odds[c]) for c in odds}
            weighted = {c: Fraction(w) for c, w in odds.items()}
            repeats = [on for q, on in zip(profiles, onpage) if q[0][2]]
            return {"shapes": weighted, "odd": Fraction(sum(1 for q in profiles if q[1]), len(profiles)), "mimic": [(q[0], q[6], q[7]) for q in profiles],          # mimic: each real item's shape, its distance from the median and from its nearest sibling
                    "page": Fraction(sum(repeats), len(repeats)) if repeats else Fraction(1, 2),          # page: how often a repeated value is one the page shows for another item of the group
                    "outside": Counter((q[0], q[3]) for q in profiles), "reach": [q[4] for q in profiles if q[4] is not None]}          # outside: per shape, how often the value lies outside what /facts still shows; reach: how far real new end values lie
        every_truth = defaultdict(set)                                   # every queue value of a group, blind or not: the mask hides them everywhere, so /facts no longer shows a sibling with such a value
        for i in items:
            if i["fact_id"] and i.get("family") and re.fullmatch(r"-?\d+(?:\.\d+)?", truth(i)):
                every_truth[i["family"]].add(Decimal(truth(i)))
        shown_truths = defaultdict(list)                                # the true values of the items the page shows, by group: a planted value that repeats one of these looks like the many repeats the page has
        for i in items:
            if i["fact_id"] and not i["blind"] and i.get("family") and re.fullmatch(r"-?\d+(?:\.\d+)?", truth(i)):
                shown_truths[i["family"]].append((i["item_id"], Decimal(truth(i))))
        profiled = [(i, q, any(k != i["item_id"] and d == Decimal(truth(i)) for k, d in shown_truths.get(i.get("family"), [])))
                    for i, q in ((i, profile_of(truth(i), i.get("siblings", ()), every_truth.get(i.get("family"), ()))) for i in eligible) if q]       # the values that could be planted: a value written in its own label can never be, and a reader can see that

        def pools_of(feasible):
            """(one pool for the whole queue, one per group): a bot judges a value against its own group."""
            keep = lambda f: [n for n, (i, _q, _o) in enumerate(profiled) if f is None or i.get("family") == f]
            made = lambda f: make_pool([profiled[n][1] for n in keep(f)], [profiled[n][2] for n in keep(f)], None if feasible is None else [feasible[n] for n in keep(f)])
            return made(None), {f: made(f) for f in {i.get("family") for i, _q, _o in profiled}}
        everyone, pools = pools_of(None)
        probe = random.Random(0)                                         # which shapes can each item take? (found by trying; the answer does not change while the queue stays the same)
        feasible = []
        for i, _q, _o in profiled:
            key = (i["item_id"], tuple(i.get("siblings", ())), i.get("limit_text", ""), tuple(sorted(every_truth.get(i.get("family"), ()))))
            if key not in self._feasible:
                use = pools.get(i.get("family")) or everyone
                page0 = [d for k, d in shown_truths.get(i.get("family"), []) if k != i["item_id"]]
                self._feasible[key] = {c for c in (use["shapes"] if use else ()) if perturb(i["value"], probe, i.get("limit_text", ""), i.get("siblings", ()), use, page0, every_truth.get(i.get("family"), ()), c) is not None}
            feasible.append(self._feasible[key])
        everyone, pools = pools_of(feasible)
        for p in rng.sample(eligible, len(eligible)):                    # the first CHALLENGES_PER_SESSION that have a plausible wrong value are used
            if len(secret) >= CHALLENGES_PER_SESSION:
                break
            page = [d for k, d in shown_truths.get(p.get("family"), []) if k != p["item_id"]]
            wrong = perturb(p["value"], rng, p.get("limit_text", ""), p.get("siblings", ()), pools.get(p.get("family")) or everyone, page, every_truth.get(p.get("family"), ()))
            if wrong is not None:
                shown[p["item_id"]] = wrong
                secret[p["item_id"]] = secrets.token_hex(8)
        changed = True
        while changed:                                                   # no item stays blind if its value can be read from anything shown (T-098); the value it then shows is the chip's own
            changed = False
            seen = set(fields)
            for v in shown.values():
                seen |= loose_numbers(v or "")
            for i in items:
                if i["blind"] and loose_numbers(truth(i)) & seen:
                    i["blind"], shown[i["item_id"]], changed = False, i["value"], True
        return items, shown, secret

    def start(self, run_id, user_id, items, seed=None, assignment=None, prior=None):
        """New session over `items` (build_queue output). At most ONE session stays open per user and run: an older open one is closed WITHOUT a score and can never be asked for one
        (T-100: it is "replaced"). `assignment` = the id of the REVIEW_ASSIGNED row this session belongs to (the app requires one). `seed` fixes the traps (see _plan). Items get opaque
        refs, new for every session. T-100: the blind tries and the matches belong to the ASSIGNMENT (a new session continues them, it does not reset them); `prior` = {fact id: (tries,
        matched)} read back from the ledger, so a restart of the server does not reset them either."""
        items, shown, secret = self._plan(items, seed)
        for i in items:
            i["ref"] = "i-" + secrets.token_hex(6)                       # opaque, different in every session: the page never sees a fact id
        sid = secrets.token_urlsafe(16)
        with self._lock:
            for old in self._sessions.values():
                if old["run_id"] == run_id and old["user_id"] == user_id and not old["finished"]:
                    old["finished"] = True
                    old["replaced"] = True
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            att = self._attempts.setdefault(assignment or f"{run_id}|{user_id}", {"tries": {}, "blind_ok": set()})
            for i in items:
                used, matched = (prior or {}).get(i["fact_id"], (0, False)) if i["fact_id"] else (0, False)
                att["tries"][i["item_id"]] = max(att["tries"].get(i["item_id"], 0), used)
                if matched:
                    att["blind_ok"].add(i["item_id"])
            self._sessions[sid] = {"run_id": run_id, "user_id": user_id, "items": items, "shown": shown, "challenges": secret, "decided": {}, "blind_ok": att["blind_ok"],
                                   "tries": att["tries"], "finished": False, "replaced": False, "scored": False, "assignment": assignment}
        return sid

    def hold_queue(self, run_id, items):
        """T-100: hide the values of a run's queue from the moment it is built, for everyone, until a finished review covers it (an assignment hides them the same way, with its traps)."""
        with self._lock:
            self._queued[run_id] = {"run_id": run_id, "user_id": None, "items": items, "shown": {i["item_id"]: i["value"] for i in items}, "challenges": {}}

    def queue_known(self, run_id):
        return run_id in self._queued or run_id in self._unbuildable

    def skip_queue(self, run_id):
        with self._lock:
            self._unbuildable.add(run_id)

    def release_queues(self, still_uncovered):
        """Forget the queue of every run that a finished review covers now."""
        with self._lock:
            for r in [r for r in self._queued if r not in still_uncovered]:
                del self._queued[r]
            self._unbuildable &= set(still_uncovered)

    def hold_assignment(self, assignment, run_id, user_id, items, seed=None):
        """T-099: from the moment a review is assigned, its queue values are hidden on every route. The store keeps the plan (the same one the session will use) so the middleware knows
        which numbers to hide before any session exists."""
        planned, shown, secret = self._plan(items, seed)
        with self._lock:
            self._assigned[assignment] = {"run_id": run_id, "user_id": user_id, "items": planned, "shown": shown, "challenges": secret, "source": items}

    def held(self, assignment):
        return assignment in self._assigned

    def held_source(self, assignment):
        """The queue items the assignment was planned from (a session of that assignment starts from the same ones), or None."""
        found = self._assigned.get(assignment)
        return found["source"] if found else None

    def release_assignments(self, still_open):
        """Forget every held assignment that is not in `still_open` (it finished)."""
        with self._lock:
            for a in [a for a in self._assigned if a not in still_open]:
                del self._assigned[a]

    def get(self, sid, run_id):
        s = self._sessions.get(sid)
        if s is None or s["run_id"] != run_id:
            raise ReviewError(404, "NO_SUCH_SESSION", "no such review session")
        return s

    def public_items(self, sid, run_id):
        """The items as the page may see them. A challenge item has exactly the same shape as any other; only its value differs."""
        s = self.get(sid, run_id)
        return [{"item_id": i["ref"], "kind": i["kind"], "label": i["label"], "unit": i["unit"], "value": s["shown"][i["item_id"]],
                 "reasons": list(i["reasons"]), "risk": str(i["risk"]), "blind": i["blind"], "location": i["location"], "decision": s["decided"].get(i["item_id"])}
                for i in s["items"]]                                     # "item_id" here is the opaque ref of this session; no fact id leaves the server

    def _item(self, s, ref):
        """The item behind an opaque ref of this session (an internal id is not accepted)."""
        for i in s["items"]:
            if i["ref"] == ref:
                return i
        raise ReviewError(404, "NO_SUCH_ITEM", "no such item in this session")

    def blind(self, sid, run_id, ref, typed, expected):
        """Compare the typed text (as a string) with the fact's value. Returns (match, tries left). Never says the right value."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            item = self._item(s, ref)
            item_id = item["item_id"]
            if not item["blind"]:
                raise ReviewError(409, "NOT_BLIND", "this item is not a blind-entry item")
            used = s["tries"].get(item_id, 0)
            if item_id in s["blind_ok"]:
                return True, BLIND_MAX_TRIES - used
            if used >= BLIND_MAX_TRIES:
                raise ReviewError(423, "BLIND_LOCKED", "too many wrong entries for this item: it can only be rejected")
            match = typed.strip() == str(expected)
            s["tries"][item_id] = used + 1
            if match:
                s["blind_ok"].add(item_id)
            return match, BLIND_MAX_TRIES - used - 1

    def decide(self, sid, run_id, ref, action):
        """accept or reject one item. A blind item can only be accepted after a matching blind entry. The answer is the same for a challenge item and any other."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            item = self._item(s, ref)
            item_id = item["item_id"]
            if item_id in s["decided"]:
                raise ReviewError(409, "ALREADY_DECIDED", "this item already has a decision")
            if action == "accept" and item["blind"] and item_id not in s["blind_ok"]:
                raise ReviewError(409, "BLIND_REQUIRED", "type the value from the source first: a blind item is accepted only after a matching entry")
            s["decided"][item_id] = action
            return item

    @staticmethod
    def score(s):
        """The honest score of a finished session. caught = challenge items rejected (of all challenges). A wrong rejection = a normal item (its value is the true one) that was rejected,
        except a blind item rejected after wrong entries only (a locked item can only be rejected); a blind item rejected with no entry tried at all does count as wrong.
        T-099: a wrong blind entry is a MISS, even if the item is then rejected (a locked item rejected after wrong entries is not a wrong rejection, but it is a miss).
        PASS only when every challenge is caught AND there is no wrong rejection AND no miss, so rejecting everything is never a pass.
        The full score goes to the ledger and the admin report only; the API tells the reviewer PASS or FAIL and nothing else (app.py)."""
        challenges = s["challenges"]
        caught = sum(1 for k in challenges if s["decided"].get(k) == "reject")
        normal = [i for i in s["items"] if i["item_id"] not in challenges]
        wrong = misses = 0
        for i in normal:
            k = i["item_id"]
            if s["decided"].get(k) == "reject" and (not i["blind"] or k in s["blind_ok"] or s["tries"].get(k, 0) == 0):
                wrong += 1
            if i["blind"] and s["tries"].get(k, 0) - (1 if k in s["blind_ok"] else 0) > 0:
                misses += 1
        acc = sum(1 for a in s["decided"].values() if a == "accept")
        return {"caught": str(caught), "total": str(len(challenges)), "challenges": f"{caught}/{len(challenges)}",
                "wrong": str(wrong), "normal": str(len(normal)), "wrong_rejections": f"{wrong}/{len(normal)}", "misses": str(misses),
                "result": "PASS" if caught == len(challenges) and wrong == 0 and misses == 0 else "FAIL",
                "accepted": str(acc), "rejected": str(len(s["decided"]) - acc)}

    def finish(self, sid, run_id):
        """Close the session once every item has a decision. Returns the score: challenges caught n/k and wrong rejections n/m (never which items), and PASS or FAIL."""
        with self._lock:
            s = self.get(sid, run_id)
            if s.get("replaced"):
                raise ReviewError(409, "SESSION_REPLACED", "this session was replaced by a newer sign-in: it has no result")
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            if len(s["decided"]) < len(s["items"]):
                raise ReviewError(409, "UNDECIDED_ITEMS", "every item needs a decision before the session can finish")
            s["finished"] = s["scored"] = True
            return self.score(s)

    def summary(self, sid, run_id):
        """T-100: only a session that was really finished (every item decided, then /finish) has a result; an open one or one that a newer sign-in replaced has none (409)."""
        with self._lock:
            s = self.get(sid, run_id)
            if s.get("replaced"):
                raise ReviewError(409, "SESSION_REPLACED", "this session was replaced by a newer sign-in: it has no result")
            if not s["finished"] or not s["scored"]:
                raise ReviewError(409, "SESSION_OPEN", "the summary is shown after the session is finished")
            return self.score(s)

    def hidden(self, run_id=None):
        """Item ids (a fact id, or "n:<block>:<k>") that belong to the queue of a session that is still open (on `run_id`, or on any run when None).
        While a session is open the document and fact answers show no value for these, so the review page is the only place a value is seen."""
        with self._lock:
            return {k for s in self._sessions.values() if not s["finished"] and (run_id is None or s["run_id"] == run_id)
                    for i in s["items"] for k in (i["item_id"], i["fact_id"]) if k}

    def hiding(self):
        """(ids, values, secret) of every open session on any run, the input of mask_response. ids = item ids, fact ids and refs. values = every value text of the items (the chip's, the true one
        and the one shown). secret = only what the reviewer must not see on the review page: the true value of each blind item and of each planted item."""
        with self._lock:
            sessions = [s for s in self._sessions.values() if not s["finished"]] + list(self._assigned.values()) + list(self._queued.values())          # T-099: an assigned review hides its values before any session exists; T-100: so does any run's queue that no finished review covers
            ids, values, secret = set(), set(), set()
            for s in sessions:
                for i in s["items"]:
                    ids |= {k for k in (i["item_id"], i["fact_id"], i.get("ref")) if k}
                    for v in (i["value"], i.get("truth"), s["shown"].get(i["item_id"])):
                        if v not in (None, "") and str(v).strip():
                            values.add(str(v).strip())
                    t = str(i.get("truth") or i["value"] or "").strip()
                    if t and (i["blind"] or i["item_id"] in s["challenges"]):
                        secret.add(t)
        return ids, values, secret

    def challenge_ids(self, sid):
        """For tests only (they hold the store): the secret challenge tokens of a session. The app never calls this."""
        return list(self._sessions[sid]["challenges"].values())

    def challenge_items(self, sid):
        """For tests only: the item ids that are challenges."""
        return list(self._sessions[sid]["challenges"])


# ---------- assignments (T-099) ----------
# A review is ASSIGNED by an admin (python -m ectd_engine.api.review assign --run R --user U): one REVIEW_ASSIGNED ledger row. From that row until the REVIEW_CHALLENGE_RESULT row that names
# the same `assignment`, the central mask hides the run's queue values on every route, with or without a session. One finished attempt per assignment; a retry needs a new assignment.
SCORE_KEYS = ("caught", "total", "wrong", "normal", "misses")          # the counts: in the ledger row and the admin report, never in an API answer
PUBLIC_RESULT_KEYS = ("run_id", "session_id", "assignment", "result")  # what /runs shows of a REVIEW_CHALLENGE_RESULT row
_ID = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


def _body(row):
    try:
        body = core.parse_payload_strict(row[4])
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def open_assignments(rows):
    """[{assignment, run_id, user_id}] of the REVIEW_ASSIGNED rows that no REVIEW_CHALLENGE_RESULT row has closed yet, oldest first. `rows` = ledger rows."""
    opened, closed = {}, set()
    for r in rows:
        if r[3] not in (ledger_run.REVIEW_ASSIGNED, ledger_run.REVIEW_CHALLENGE_RESULT):
            continue
        body = _body(r)
        if not body or not body.get("assignment"):
            continue
        if r[3] == ledger_run.REVIEW_ASSIGNED:
            opened[body["assignment"]] = {"assignment": body["assignment"], "run_id": body.get("run_id"), "user_id": body.get("user_id")}
        else:
            closed.add(body["assignment"])
    return [a for k, a in opened.items() if k not in closed]


def blind_history(rows, assignment):
    """{fact id: (tries used, matched)} of the blind entries already logged under an assignment (REVIEW_BLIND rows). A new session, or a restarted server, continues these: signing in again
    is never a way to get more tries (T-100)."""
    out = {}
    for r in rows:
        body = _body(r) if r[3] == ledger_run.REVIEW_BLIND else None
        if not body or body.get("assignment") != assignment or not body.get("fact_id"):
            continue
        used, matched = out.get(body["fact_id"], (0, False))
        if not matched:
            out[body["fact_id"]] = (used + 1, bool(body.get("match")))
    return out


def fact_set_hash(items):
    """A fingerprint of the facts a review covers (fact id and true value of every queue item), NOT of the run id. The traps are seeded on user + this, so a new run of the same facts
    shows the same traps (T-099: a re-roll by making a new run teaches nothing)."""
    keyed = sorted((str(i.get("fact_id") or i["item_id"]), str(i.get("truth") or i.get("value") or "")) for i in items)
    return hashlib.sha256(json.dumps(keyed, separators=(",", ":")).encode("utf-8")).hexdigest()


def public_payload(event_type, payload):
    """A ledger row's payload as /runs may show it: the counts of a finished review (caught, total, wrong, normal, misses) are left out, always (also after the review): with them a
    reviewer could find the traps by trying again. They stay in the ledger and the admin report."""
    if event_type == ledger_run.REVIEW_CHALLENGE_RESULT and isinstance(payload, dict):
        return {k: v for k, v in payload.items() if k in PUBLIC_RESULT_KEYS}
    return payload


def assign(conn, key, run_id, user_id, table=core.DEFAULT_TABLE, actor="admin"):
    """Log one REVIEW_ASSIGNED row for (run, user) and return the new assignment id. The run must have ledger rows."""
    if not _ID.match(run_id or "") or not _ID.match(user_id or ""):
        raise ReviewError(400, "BAD_ID", "run id and user id may only have letters, digits . _ -")
    if not any(r[3] == "RENDER" and (_body(r) or {}).get("run_id") == run_id for r in core.fetch_rows(conn, table)):
        raise ReviewError(404, "NO_SUCH_RUN", f"run {run_id} has no RENDER row in the ledger: there is no document to review")
    aid = "A-" + secrets.token_hex(6)
    core.append(conn, key, actor, ledger_run.REVIEW_ASSIGNED, {"run_id": run_id, "user_id": user_id, "assignment": aid}, table)
    return aid


def report(rows, run_id=None, user_id=None):
    """The finished reviews with their counts (admin only): one dict per REVIEW_CHALLENGE_RESULT row, oldest first."""
    out = []
    for r in rows:
        body = _body(r) if r[3] == ledger_run.REVIEW_CHALLENGE_RESULT else None
        if body and (run_id is None or body.get("run_id") == run_id) and (user_id is None or r[2] == user_id):
            out.append({"seq": r[0], "at": r[1], "user": r[2], "run": body.get("run_id"), "assignment": body.get("assignment"), "result": body.get("result"),
                        **{k: body.get(k) for k in SCORE_KEYS}})
    return out


def main(argv=None, conn=None, key=None, table=core.DEFAULT_TABLE, out=print):
    """The admin command line: `assign --run R --user U` (logs REVIEW_ASSIGNED) and `report [--run R] [--user U]` (the counts of finished reviews). A test passes its own connection, key and table."""
    ap = argparse.ArgumentParser(prog="python -m ectd_engine.api.review", description="review assignments (admin)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("assign", help="assign one review of a run to a user")
    a.add_argument("--run", required=True)
    a.add_argument("--user", required=True)
    r = sub.add_parser("report", help="counts of the finished reviews")
    r.add_argument("--run")
    r.add_argument("--user")
    args = ap.parse_args(argv)
    own = conn is None
    if own:
        from ectd_engine.db import postgres
        conn = postgres.connect()
    try:
        if args.cmd == "assign":
            out(f"assigned: {assign(conn, key or core.load_key(), args.run, args.user, table)}")
        else:
            for row in report(core.fetch_rows(conn, table), args.run, args.user):
                out("  ".join(f"{k}={v}" for k, v in row.items()))
        return 0
    except (ReviewError, core.LedgerError) as e:
        out(f"refused: {getattr(e, 'message', e)}")
        return 1
    finally:
        if own:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
