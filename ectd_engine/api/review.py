"""The review queue: which items need a human, how risky each is (an integer table), blind entry, and hidden challenge items. All logic is here; the web page only shows it."""
import random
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
    "NEAR_LIMIT": 30,        # the value is within NEAR_LIMIT_PERCENT of a limit
}
BLIND_THRESHOLD = 80          # risk >= this: the reviewer types the value from the source and never sees the system's value
NEAR_LIMIT_PERCENT = 5        # "within 5% of the limit" = distance to the limit <= 5% of the limit
CHALLENGES_PER_SESSION = 3    # hidden wrong values per review session
BLIND_MAX_TRIES = 3           # wrong typed values per item and session before it is locked
MAX_SESSIONS = 500            # sessions kept in memory; the oldest goes first
CHIP_STATE_REASONS = ("MISMATCH", "UNTRACED", "STALE", HUMAN_REVIEW, "DRAFT_UNCHECKED")


class ReviewError(Exception):
    """A refused review call: `status` = HTTP code, `code` = reason word. The message never repeats an item id or a typed value."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---------- the queue ----------

def limit_reasons(row, value_text):
    """Reasons from the fact's limit: OOS (outside), NEAR_LIMIT (inside but within NEAR_LIMIT_PERCENT of a bound), CHECK_FAILED (a limit that cannot be read: fail closed). Decimal only."""
    text = str((row or {}).get("limit_text") or "").strip()
    if not text:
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
    for bound in limit:
        if bound is not None and bound != 0 and abs(value - bound) * 100 <= NEAR_LIMIT_PERCENT * abs(bound):
            return ["NEAR_LIMIT"]
    return []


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


def build_queue(doc_blocks, snapshot, check_of):
    """The items that need a human, riskiest first. `doc_blocks` = section_doc.build_doc()["blocks"]; `check_of(fact_id)` = "PASS" | "CHECK_FAILED" | None (no source).
    Empty when every chip is VERIFIED, every highlight passes and no value is out of or near a limit. Order: risk high to low, then item id (stable)."""
    found = {}
    for block in doc_blocks:
        loose = 0
        for c in block["content"]:
            if c["type"] != "chip":
                continue
            fid = c["fact_id"]
            key = fid if fid else f"n:{block['id']}:{loose}"
            if not fid:
                loose += 1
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
            it["reasons"].update(limit_reasons(it["row"], g[0]))
        if is_extrapolated(it["row"]):
            it["reasons"].add("EXTRAPOLATED")
    items = []
    for it in found.values():
        if not it["reasons"]:
            continue
        reasons = sorted(it["reasons"], key=lambda r: (-RISK_TABLE[r], r))
        risk = sum(RISK_TABLE[r] for r in reasons)
        items.append({"item_id": it["item_id"], "fact_id": it["fact_id"], "kind": it["kind"], "label": it["label"], "unit": it["unit"], "value": it["value"],
                      "reasons": reasons, "risk": risk, "blind": bool(it["fact_id"]) and risk >= BLIND_THRESHOLD, "location": location_of(it["row"])})
    items.sort(key=lambda i: (-i["risk"], i["item_id"]))
    return items


# ---------- the planted wrong values ----------

def _last_digit_up(text):
    for i in range(len(text) - 1, -1, -1):
        if text[i].isdigit():
            return text[:i] + str((int(text[i]) + 1) % 10) + text[i + 1:]
    return text


def _swap_first_digits(text):
    idx = [i for i, ch in enumerate(text) if ch.isdigit()]
    if len(idx) < 2 or text[idx[0]] == text[idx[1]]:
        return text
    chars = list(text)
    chars[idx[0]], chars[idx[1]] = chars[idx[1]], chars[idx[0]]
    return "".join(chars)


def _shift_decimal(text):
    try:
        return format(Decimal(text).scaleb(1), "f")
    except InvalidOperation:
        return text


PERTURBATIONS = (_last_digit_up, _swap_first_digits, _shift_decimal)       # the perturbation table; the first one that changes the text is used


def perturb(value_text, rng):
    """A deliberately wrong version of a number, or None when it has no digit. Always different from the input; never a float."""
    start = rng.randrange(len(PERTURBATIONS))
    for k in range(len(PERTURBATIONS)):
        out = PERTURBATIONS[(start + k) % len(PERTURBATIONS)](value_text)
        if out != value_text:
            return out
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
        eligible = [i for i in items if i["fact_id"] and not i["blind"] and any(ch.isdigit() for ch in i["value"])]
        picks = rng.sample(eligible, min(CHALLENGES_PER_SESSION, len(eligible)))
        shown, secret = {}, {}
        for i in items:
            shown[i["item_id"]] = None if i["blind"] else i["value"]
        for p in picks:
            wrong = perturb(p["value"], rng)
            if wrong is not None:
                shown[p["item_id"]] = wrong
                secret[p["item_id"]] = secrets.token_hex(8)
        sid = secrets.token_urlsafe(16)
        with self._lock:
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
            self._sessions[sid] = {"run_id": run_id, "user_id": user_id, "items": items, "shown": shown, "challenges": secret, "decided": {}, "blind_ok": set(),
                                   "tries": {}, "finished": False, "caught": 0}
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

    def finish(self, sid, run_id):
        """Close the session once every item has a decision. Returns the summary: challenges caught n/total (never which ones)."""
        with self._lock:
            s = self.get(sid, run_id)
            if s["finished"]:
                raise ReviewError(409, "SESSION_FINISHED", "this review session is finished")
            if len(s["decided"]) < len(s["items"]):
                raise ReviewError(409, "UNDECIDED_ITEMS", "every item needs a decision before the session can finish")
            caught = sum(1 for k in s["challenges"] if s["decided"][k] == "reject")
            s["finished"], s["caught"] = True, caught
            acc = sum(1 for a in s["decided"].values() if a == "accept")
            return {"caught": str(caught), "total": str(len(s["challenges"])), "challenges": f"{caught}/{len(s['challenges'])}", "accepted": str(acc), "rejected": str(len(s["decided"]) - acc)}

    def summary(self, sid, run_id):
        s = self.get(sid, run_id)
        if not s["finished"]:
            raise ReviewError(409, "SESSION_OPEN", "the summary is shown after the session is finished")
        n, total = s["caught"], len(s["challenges"])
        acc = sum(1 for a in s["decided"].values() if a == "accept")
        return {"caught": str(n), "total": str(total), "challenges": f"{n}/{total}", "accepted": str(acc), "rejected": str(len(s["decided"]) - acc)}

    def challenge_ids(self, sid):
        """For tests only (they hold the store): the secret challenge tokens of a session. The app never calls this."""
        return list(self._sessions[sid]["challenges"].values())

    def challenge_items(self, sid):
        """For tests only: the item ids that are challenges."""
        return list(self._sessions[sid]["challenges"])
