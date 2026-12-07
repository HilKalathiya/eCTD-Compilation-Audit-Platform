"""The review queue: which items need a human, how risky each is (an integer table), blind entry, and hidden challenge items. All logic is here; the web page only shows it."""
import hashlib
import random
import re
import secrets
import threading
from decimal import Decimal, InvalidOperation

from ectd_engine.api import evidence
from ectd_engine.api.section_doc import VERIFIED, HUMAN_REVIEW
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
MAX_STEPS = 50                # a planted wrong value is the true value moved by 1..MAX_STEPS units of its last decimal
CHALLENGES_PER_SESSION = 3    # hidden wrong values per review session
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
SHOWS_VALUES = ("/evidence/", "/evidence-file/", "/sources/", "/review/")
DERIVED_KEYS = frozenset({"value", "value_text", "month", "numbers", "text", "number", "v23", "v32_graph", "v32_saved", "typed"})      # fields that hold or repeat a value
_TOKEN_BEFORE, _TOKEN_AFTER = r"(?<![\w.|:/\-])", r"(?![\w|:/\-]|\.\d)"      # a value standing alone: not inside a longer number, a date, a time or a fact id


def _distinctive(text):
    """A value that is safe to hide wherever it stands alone: a decimal or 4+ characters. A short whole number ("36") is hidden only next to its fact id, under a value field, or inside a text."""
    return "." in text or len(text) >= 4


def _scrub(node, ids, rx, values, tied, key):
    if isinstance(node, dict):
        tied = tied or any(isinstance(x, str) and x in ids for x in node.values())          # this object names a queue item: every value field in it (and below it) is derived from it
        return {k: _scrub(x, ids, rx, values, tied, k) for k, x in node.items()}
    if isinstance(node, list):
        return None if key in DERIVED_KEYS and tied else [_scrub(x, ids, rx, values, tied, key) for x in node]
    if isinstance(node, bool) or node is None:
        return node
    if isinstance(node, str):
        whole = node.strip()
        if node in ids:
            return node
        if key in DERIVED_KEYS and (tied or whole in values or rx.search(node)):
            return None
        if rx.search(node):
            return node if whole in values and not _distinctive(whole) else None
        return node
    return None if key in DERIVED_KEYS and tied else node


def mask_response(path, data, ids, values):
    """The JSON answer of one call with every value of an open session's queue removed (null). `ids` = item and fact ids, `values` = the shown and the true value texts.
    A leaf becomes null when it sits in a value field of an object that names a queue item, or equals a value, or is a text that contains one (as a standalone number).
    No route is named here except the allow-list: a route added later is masked without a change."""
    if path.startswith(SHOWS_VALUES) or not values:
        return data
    ordered = sorted(values, key=len, reverse=True)
    rx = re.compile(_TOKEN_BEFORE + "(?:" + "|".join(re.escape(v) for v in ordered) + ")" + _TOKEN_AFTER)
    return _scrub(data, ids, rx, values, False, None)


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
    by_attribute = {}                                                     # the sibling distribution: values of the same attribute and unit, whatever the condition or month
    for fid, row in snapshot.items():
        if isinstance(row, dict) and row.get("attribute") and limit_applies(fid, row) and row.get("value_text") not in (None, ""):
            by_attribute.setdefault((str(row["attribute"]), str(row.get("unit") or "")), []).append((fid, str(row["value_text"])))
    items = []
    for it in found.values():
        if not it["reasons"]:
            continue
        reasons = sorted(it["reasons"], key=lambda r: (-RISK_TABLE[r], r))
        risk = sum(RISK_TABLE[r] for r in reasons)
        row, fid = it["row"] or {}, it["fact_id"]
        sibs = [t for f, t in by_attribute.get((str(row.get("attribute") or ""), str(row.get("unit") or "")), []) if f != fid] if fid and row.get("attribute") else []
        truth = X._graph_fact(snapshot, fid) if fid else None
        items.append({"siblings": sibs, "truth": truth[0] if truth else None, "item_id": it["item_id"],  # siblings and truth: for the planted value and the masking only; never sent to the page
                      "fact_id": it["fact_id"], "kind": it["kind"], "label": it["label"], "unit": it["unit"], "value": it["value"],
                      "reasons": reasons, "risk": risk, "blind": bool(it["fact_id"]) and risk >= BLIND_THRESHOLD, "location": location_of(it["row"]),
                      "limit_text": str((it["row"] or {}).get("limit_text") or "") if limit_applies(it["fact_id"], it["row"]) else ""})      # limit_text: used only to keep a planted value in range; never sent to the page
    items.sort(key=lambda i: (-i["risk"], i["item_id"]))
    return items


# ---------- the planted wrong values ----------

def _digit_count(text):
    return sum(ch.isdigit() for ch in text)


def perturb(value_text, rng, limit_text="", siblings=()):
    """A deliberately wrong version of a number that looks exactly like a real one, or None when there is no such value.
    Same decimals, same digit count, same sign (the unit is not touched: the page shows the item's own unit). The value moves by 1..MAX_STEPS units of its last decimal and stays
    plausible. First choice: inside the range of its siblings (the other facts of the same attribute and unit), and inside the spec range when it has one.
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
    tries = []
    if any(d != v for d in sibs):
        tries.append((min(sibs + [v]), max(sibs + [v]), True))
    tries.append((v - width, v + width, False))
    unit = Decimal(1).scaleb(v.as_tuple().exponent)                     # one unit of the last decimal
    digits = _digit_count(str(value_text).strip())
    for low, high, from_siblings in tries:
        if limit is not None:
            if limit[0] is not None and limit[1] is not None and not from_siblings:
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

    def start(self, run_id, user_id, items):
        """New session over `items` (build_queue output). Picks the challenge items now and keeps them secret."""
        rng = self.rng
        eligible = [i for i in items if i["fact_id"] and not i["blind"] and i["value"] and any(ch.isdigit() for ch in i["value"])]
        shown, secret = {}, {}
        for i in items:
            shown[i["item_id"]] = None if i["blind"] else i["value"]
        for p in rng.sample(eligible, len(eligible)):                    # random order; the first CHALLENGES_PER_SESSION that have a plausible wrong value are used
            if len(secret) >= CHALLENGES_PER_SESSION:
                break
            wrong = perturb(p["value"], rng, p.get("limit_text", ""), p.get("siblings", ()))
            if wrong is not None:
                shown[p["item_id"]] = wrong
                secret[p["item_id"]] = secrets.token_hex(8)
        sid = secrets.token_urlsafe(16)
        with self._lock:
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[sid] = {"run_id": run_id, "user_id": user_id, "items": items, "shown": shown, "challenges": secret, "decided": {}, "blind_ok": set(),
                                   "tries": {}, "finished": False}
        return sid

    def get(self, sid, run_id):
        s = self._sessions.get(sid)
        if s is None or s["run_id"] != run_id:
            raise ReviewError(404, "NO_SUCH_SESSION", "no such review session")
        return s

    def public_items(self, sid, run_id):
        """The items as the page may see them. A challenge item has exactly the same shape as any other; only its value differs."""
        s = self.get(sid, run_id)
        return [{"item_id": i["item_id"], "fact_id": i["fact_id"], "kind": i["kind"], "label": i["label"], "unit": i["unit"], "value": s["shown"][i["item_id"]],
                 "reasons": list(i["reasons"]), "risk": str(i["risk"]), "blind": i["blind"], "location": i["location"], "decision": s["decided"].get(i["item_id"])}
                for i in s["items"]]

    def _item(self, s, item_id):
        for i in s["items"]:
            if i["item_id"] == item_id:
                return i
        raise ReviewError(404, "NO_SUCH_ITEM", "no such item in this session")

    def blind(self, sid, run_id, item_id, typed, expected):
        """Compare the typed text (as a string) with the fact's value. Returns (match, tries left). Never says the right value."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            item = self._item(s, item_id)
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

    def decide(self, sid, run_id, item_id, action):
        """accept or reject one item. A blind item can only be accepted after a matching blind entry. The answer is the same for a challenge item and any other."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            item = self._item(s, item_id)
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
        PASS only when every challenge is caught AND there is no wrong rejection, so rejecting everything is never a pass."""
        challenges = s["challenges"]
        caught = sum(1 for k in challenges if s["decided"].get(k) == "reject")
        normal = [i for i in s["items"] if i["item_id"] not in challenges]
        wrong = 0
        for i in normal:
            k = i["item_id"]
            if s["decided"].get(k) == "reject" and (not i["blind"] or k in s["blind_ok"] or s["tries"].get(k, 0) == 0):
                wrong += 1
        acc = sum(1 for a in s["decided"].values() if a == "accept")
        return {"caught": str(caught), "total": str(len(challenges)), "challenges": f"{caught}/{len(challenges)}",
                "wrong": str(wrong), "normal": str(len(normal)), "wrong_rejections": f"{wrong}/{len(normal)}",
                "result": "PASS" if caught == len(challenges) and wrong == 0 else "FAIL",
                "accepted": str(acc), "rejected": str(len(s["decided"]) - acc)}

    def finish(self, sid, run_id):
        """Close the session once every item has a decision. Returns the score: challenges caught n/k and wrong rejections n/m (never which items), and PASS or FAIL."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            if len(s["decided"]) < len(s["items"]):
                raise ReviewError(409, "UNDECIDED_ITEMS", "every item needs a decision before the session can finish")
            s["finished"] = True
            return self.score(s)

    def summary(self, sid, run_id):
        s = self.get(sid, run_id)
        if not s["finished"]:
            raise ReviewError(409, "SESSION_OPEN", "the summary is shown after the session is finished")
        return self.score(s)

    def hidden(self, run_id=None):
        """Item ids (a fact id, or "n:<block>:<k>") that belong to the queue of a session that is still open (on `run_id`, or on any run when None).
        While a session is open the document and fact answers show no value for these, so the review page is the only place a value is seen."""
        with self._lock:
            return {k for s in self._sessions.values() if not s["finished"] and (run_id is None or s["run_id"] == run_id)
                    for i in s["items"] for k in (i["item_id"], i["fact_id"]) if k}

    def hiding(self):
        """(ids, values) of every open session on any run: the item and fact ids, and the value texts (the one the page shows and the true one). Input of mask_response."""
        with self._lock:
            open_items = [i for s in self._sessions.values() if not s["finished"] for i in s["items"]]
        ids = {k for i in open_items for k in (i["item_id"], i["fact_id"]) if k}
        values = {str(v).strip() for i in open_items for v in (i["value"], i.get("truth")) if v not in (None, "") and str(v).strip()}
        return ids, values

    def challenge_ids(self, sid):
        """For tests only (they hold the store): the secret challenge tokens of a session. The app never calls this."""
        return list(self._sessions[sid]["challenges"].values())

    def challenge_items(self, sid):
        """For tests only: the item ids that are challenges."""
        return list(self._sessions[sid]["challenges"])
