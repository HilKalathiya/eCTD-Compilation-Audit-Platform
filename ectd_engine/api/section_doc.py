"""Builds the section workspace document for GET /sections/{run_id}/doc and checks edited prose for POST /sections/{run_id}/draft-text; every chip state is decided here, in Python."""
import csv
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from ectd_engine.render.numbers import find_numbers
from ectd_engine.summary import crosscheck as X
from ectd_engine.validator.validator import FORBIDDEN

MARK = "HUMAN REVIEW REQUIRED:"
VERIFIED, MISMATCH, UNTRACED, STALE, HUMAN_REVIEW, DRAFT_UNCHECKED = "VERIFIED", "MISMATCH", "UNTRACED", "STALE", "HUMAN_REVIEW", "DRAFT_UNCHECKED"
STATES = (VERIFIED, MISMATCH, UNTRACED, STALE, HUMAN_REVIEW, DRAFT_UNCHECKED)
LEAF = "⁣"                       # one invisible character stands for one chip in a block's text, so offsets match the editor (a chip is 1 position)
MAX_BLOCKS, MAX_PART = 500, 20000     # size limits for an edited draft
MAX_BODY, MAX_PARTS = 200 * 1024, 500  # T-091: a draft body may hold at most 200 KB and 500 parts (more = 413, before any processing)
PART_KEYS = {"text": {"t", "text"}, "chip": {"t", "fact_id"}}   # T-091: a chip is a pointer (fact_id only); the browser never sends a value, state or unit


class DraftError(Exception):
    """A draft body that is refused: `status` is the HTTP code, `message` never repeats what the client sent."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def precheck_draft(data):
    """T-091: size and shape rules on the parsed JSON body, before any run file is read. 413 = too many parts; 400 = a part carries a field it must not
    (a chip with a value/state/unit, or no fact_id) . Everything else (types, lengths) is left to the request model (422)."""
    blocks = data.get("blocks") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        return
    total = sum(len(b["parts"]) for b in blocks if isinstance(b, dict) and isinstance(b.get("parts"), list))
    if total > MAX_PARTS:
        raise DraftError(413, f"a draft may hold at most {MAX_PARTS} parts")
    for b in blocks:
        for p in (b.get("parts") if isinstance(b, dict) and isinstance(b.get("parts"), list) else []):
            kind = p.get("t") if isinstance(p, dict) else None
            if kind not in PART_KEYS:
                continue
            if set(p) - PART_KEYS[kind]:
                raise DraftError(400, "a part has a field that is not allowed: a chip carries fact_id only, a text part carries text only")
            if kind == "chip" and not (isinstance(p.get("fact_id"), str) and p["fact_id"]):
                raise DraftError(400, "a chip needs a fact_id (a number without one must be sent as text)")
            for field in ("text", "fact_id"):                          # T-092: the saved file marks a chip as [[fact_id]], so typed text may never hold that mark
                v = p.get(field)
                if isinstance(v, str) and ("[[" in v or "]]" in v):
                    raise DraftError(400, "TOKEN_IN_TEXT: the characters [[ and ]] are reserved for fact chips and cannot be typed")


# ---------- reading the saved HTML ----------

class _Blocks(HTMLParser):
    """Blocks of the saved HTML in order: heading, paragraph or table row; each holds text pieces and number spans (class "n" with data-src)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self._body, self._cur, self._cells, self._cell, self._chip, self._spans, self._claims, self._unit = False, None, None, None, None, [], [], ""

    def _target(self):
        return self._cell if self._cell is not None else (self._cur["pieces"] if self._cur else None)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "body":
            self._body = True
        elif not self._body:
            return
        elif tag in ("h1", "h2", "h3", "p") and self._cells is None:
            self._cur, self._claims = {"type": "heading" if tag[0] == "h" else "paragraph", "level": int(tag[1]) if tag[0] == "h" else 0, "pieces": [], "unit": a.get("data-section", "")}, []
        elif tag == "table":
            self._unit = a.get("data-section", "")
        elif tag == "tr":
            self._cells, self._claims = [], []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "span":
            cls = a.get("class", "")
            self._spans.append(cls)
            if cls == "n":
                self._chip = [a.get("data-src", ""), ""]
            elif cls == "claim" and a.get("data-src"):
                self._claims.extend(x for x in a["data-src"].split(";") if x)

    def handle_data(self, data):
        if not self._body:
            return
        if self._chip is not None:
            self._chip[1] += data
            return
        t = self._target()
        if t is not None:
            t.append(("text", data))

    def handle_endtag(self, tag):
        if tag == "span" and self._spans:
            cls = self._spans.pop()
            if cls == "n" and self._chip is not None:
                t = self._target()
                if t is not None:
                    t.append(("chip", self._chip[0], self._chip[1]))
                self._chip = None
        elif tag in ("td", "th") and self._cell is not None:
            self._cells.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._cells is not None:
            pieces = []
            for i, cell in enumerate(self._cells):
                pieces += ([("text", "\t")] if i else []) + cell
            self.blocks.append({"type": "row", "level": 0, "pieces": pieces, "unit": self._unit, "claims": self._claims})
            self._cells = None
        elif tag in ("h1", "h2", "h3", "p") and self._cur is not None and self._cells is None:
            self._cur["claims"] = self._claims
            self.blocks.append(self._cur)
            self._cur = None


def read_blocks(html_path):
    parser = _Blocks()
    parser.feed(Path(html_path).read_text(encoding="utf-8"))
    parser.close()
    for b in parser.blocks:                                # join neighbouring text pieces, so a number is never cut in two
        merged = []
        for p in b["pieces"]:
            if p[0] == "text" and merged and merged[-1][0] == "text":
                merged[-1] = ("text", merged[-1][1] + p[1])
            else:
                merged.append(p)
        b["pieces"] = merged
    return parser.blocks


def read_placement_labels(render_dir):
    """{fact_id: label} from placements.jsonl (the writer's own placeholder name for each number)."""
    path = Path(render_dir) / "placements.jsonl"
    out = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                p = json.loads(line)
                out.setdefault(p["id"], p.get("label", ""))
    return out


def read_trace(render_dir):
    """{(fact_id, number): set of verdicts} of the HTML rows in crosscheck.csv; empty if the file is missing."""
    path = Path(render_dir) / "crosscheck.csv"
    out = {}
    if path.is_file():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                if r.get("format") == "html" and r.get("fact_id"):
                    out.setdefault((r["fact_id"], r.get("number", "")), set()).add(r.get("verdict", ""))
    return out


# ---------- the state of one chip ----------

def chip_state(fact_id, shown, snapshot, trace, current, review):
    """(state, unit, reason) for one number. Order: UNTRACED, MISMATCH, STALE, HUMAN_REVIEW, VERIFIED (a worse state is never hidden by a better one).

    VERIFIED = the shown value equals the fact store of the run AND the cross-check traced it (MATCH). STALE = the fact store of NOW holds another value
    than the run's snapshot (a fact that cannot be found now is not called stale). HUMAN_REVIEW = a number inside the HUMAN REVIEW REQUIRED block."""
    if not fact_id:
        return UNTRACED, "", "the number has no fact id"
    g = X._graph_fact(snapshot, fact_id)
    if g is None:
        return MISMATCH, "", "the fact id is not in the fact store of this run"
    value, unit, _ = g
    if shown != value:
        return MISMATCH, unit, f"the text shows {shown} but the fact store holds {value}"
    verdicts = trace.get((fact_id, shown), set())
    if "FAIL" in verdicts:
        return MISMATCH, unit, "the cross-check failed this number"
    if "MATCH" not in verdicts:
        return MISMATCH, unit, "the cross-check did not trace this number"
    if current:
        try:
            now = X._graph_fact(current, fact_id)
        except (KeyError, TypeError, ValueError):
            now = None
        if now is not None and now[0] != value:
            return STALE, unit, f"the fact store now holds {now[0]}; the run used {value}"
    if review:
        return HUMAN_REVIEW, unit, "this number sits in the human review route"
    return VERIFIED, unit, "the text equals the fact store and the cross-check traced it"


def build_doc(render_dir, snapshot, current=None):
    """The document: {"blocks": [...], "counts": {state: "n"}}. Content nodes are {"type":"text","text"} or {"type":"chip", fact_id, label, value, unit, state, reason}.
    A number in plain text (no span, not on the exempt list) becomes a chip with fact_id null and state UNTRACED."""
    render_dir = Path(render_dir)
    labels, trace = read_placement_labels(render_dir), read_trace(render_dir)
    counts = {s: 0 for s in STATES}
    blocks = []
    for n, raw in enumerate(read_blocks(render_dir / "M23.html")):
        text = "".join(p[1] if p[0] == "text" else p[2] for p in raw["pieces"])
        review = text.lstrip().startswith(MARK)
        # untraced numbers: found in the whole block text, kept only where no number span sits
        covered, pos = [], 0
        for p in raw["pieces"]:
            size = len(p[1] if p[0] == "text" else p[2])
            if p[0] == "chip":
                covered.append((pos, pos + size))
            pos += size
        loose = [(off, off + len(tx)) for off, tx in find_numbers(text) if not any(s < off + len(tx) and off < e for s, e in covered)]
        content, pos = [], 0
        for p in raw["pieces"]:
            if p[0] == "chip":
                state, unit, reason = chip_state(p[1], p[2], snapshot, trace, current, review)
                content.append({"type": "chip", "fact_id": p[1] or None, "label": labels.get(p[1], ""), "value": p[2], "unit": unit, "state": state, "reason": reason})
                counts[state] += 1
                pos += len(p[2])
                continue
            end, cut = pos + len(p[1]), 0
            for s, e in loose:
                if pos <= s and e <= end:
                    if s - pos > cut:
                        content.append({"type": "text", "text": p[1][cut:s - pos]})
                    content.append({"type": "chip", "fact_id": None, "label": "", "value": p[1][s - pos:e - pos], "unit": "", "state": UNTRACED, "reason": "the number has no fact id"})
                    counts[UNTRACED] += 1
                    cut = e - pos
            if cut < len(p[1]):
                content.append({"type": "text", "text": p[1][cut:]})
            pos = end
        blocks.append({"id": f"b{n}", "type": raw["type"], "level": str(raw["level"]), "human_review": review, "linked_facts": raw.get("claims", []) if review else [], "content": content})
    return {"blocks": blocks, "counts": {k: str(v) for k, v in counts.items()}}


def chip_ids(blocks):
    """The fact ids of all chips that have one, in document order (a repeated id is listed as often as it occurs)."""
    out = []
    for b in blocks:
        out += [c["fact_id"] for c in b["content"] if c["type"] == "chip" and c["fact_id"]]
    return out


# ---------- checking edited prose ----------

def block_text(parts):
    """(text for the digit rule with one LEAF per chip, text for the saved file with [[fact_id]]). A chip is only a pointer: no value is read from it."""
    plain, saved = "", ""
    for p in parts:
        if p["t"] == "chip":
            plain += LEAF
            saved += "[[" + p["fact_id"] + "]]"
        else:
            plain += p.get("text") or ""
            saved += p.get("text") or ""
    return plain, saved


def fill_values(text, snapshot):
    """Read side of a saved draft: every [[fact_id]] is replaced by the value of the run's fact store (a fact id that is not there stays as it is)."""
    def one(m):
        g = X._graph_fact(snapshot, m.group(1))
        return m.group(0) if g is None else g[0]
    return re.sub(r"\[\[([^\[\]]+)\]\]", one, text)


def review_ids(doc_blocks):
    """Fact ids that sit in a HUMAN REVIEW block of the run's document."""
    return {c["fact_id"] for b in doc_blocks if b["human_review"] for c in b["content"] if c["type"] == "chip" and c["fact_id"]}


def draft_chips(blocks, snapshot, current, review, trace=None):
    """The chips of an edited draft in order, with the value READ FROM THE RUN'S FACT STORE (the page never sends one): [{fact_id, value, unit, state, reason}].
    A chip is a pointer, so its value equals the store by construction; that alone is NOT a check (T-093). `trace` = read_trace(run folder).
    State: MISMATCH = not a fact of this run, or the run's cross-check has a FAIL row for it; STALE = the store of NOW holds another value;
    HUMAN_REVIEW = the chip sits in the review route; DRAFT_UNCHECKED = the cross-check has no MATCH row for this fact and value;
    VERIFIED only with a MATCH row (an independent second path) and nothing worse."""
    trace = trace or {}
    verdicts_of = {}
    for (tf, _num), vs in trace.items():
        verdicts_of.setdefault(tf, set()).update(vs)
    out = []
    for b in blocks:
        for p in b["parts"]:
            if p["t"] != "chip":
                continue
            fid = p["fact_id"]
            g = X._graph_fact(snapshot, fid)
            if g is None:
                out.append({"fact_id": fid, "value": "", "unit": "", "state": MISMATCH, "reason": "the fact id is not in the fact store of this run"})
                continue
            value, unit, _ = g
            try:
                now = X._graph_fact(current, fid) if current else None
            except (KeyError, TypeError, ValueError):
                now = None
            if "FAIL" in verdicts_of.get(fid, set()):
                state, reason = MISMATCH, "the cross-check failed this fact"
            elif now is not None and now[0] != value:
                state, reason = STALE, f"the fact store now holds {now[0]}; the run used {value}"
            elif fid in review:
                state, reason = HUMAN_REVIEW, "this number sits in the human review route"
            elif "MATCH" not in trace.get((fid, value), set()):
                state, reason = DRAFT_UNCHECKED, "the value is read from the fact store, but the cross-check of the run did not trace this fact"
            else:
                state, reason = VERIFIED, "the value equals the fact store and the cross-check traced it"
            out.append({"fact_id": fid, "value": value, "unit": unit, "state": state, "reason": reason})
    return out


def check_draft(original_ids, blocks):
    """Verdict of an edited draft: {"verdict": "PASS"|"FAIL", "problems": [...], "untraced": [...], "chip_removed": bool, "lines": [saved text per block]}.

    Rules (each has a planted test): (a) the digit rule of the writer loop (render/numbers.find_numbers, number words included) on the prose;
    the validator's FORBIDDEN form; the chips must be the run's chips, same fact ids, same count, same order (T-091): a fact id that is not
    one of the run's = UNKNOWN_FACT; one gone = CHIP_REMOVED (a blocker); one more than before = CHIP_DUPLICATED; the same chips in another order = CHIP_ORDER_CHANGED."""
    problems, untraced, lines, ids = [], [], [], []
    for b in blocks:
        plain, saved = block_text(b["parts"])
        lines.append(saved)
        ids += [p["fact_id"] for p in b["parts"] if p["t"] == "chip" and p.get("fact_id")]
        for off, tx in find_numbers(plain):
            untraced.append({"block": b["id"], "start": str(off), "end": str(off + len(tx)), "text": tx})
            problems.append({"code": "UNTRACED_NUMBER", "block": b["id"], "message": f"{tx!r} is typed text; every number must be a fact chip"})
        if FORBIDDEN.search(saved):
            problems.append({"code": "FORBIDDEN_FORM", "block": b["id"], "message": "markdown bullets, headings or first-person phrases are not allowed"})
    known = set(original_ids)
    unknown = sorted(set(ids) - known)
    for fid in unknown:
        problems.append({"code": "UNKNOWN_FACT", "block": "", "message": f"chip {fid} is not a fact of this run"})
    have, removed = list(ids), []
    for fid in original_ids:
        if fid in have:
            have.remove(fid)
        else:
            removed.append(fid)
    for fid in removed:
        problems.append({"code": "CHIP_REMOVED", "block": "", "message": f"chip {fid} was removed from the section (blocker)"})
    extra = sorted(f for f in have if f in known)               # what is left over after matching: chips of the run that appear more often than before
    for fid in extra:
        problems.append({"code": "CHIP_DUPLICATED", "block": "", "message": f"chip {fid} appears more often than in the run"})
    if not (unknown or removed or extra) and ids != list(original_ids):
        problems.append({"code": "CHIP_ORDER_CHANGED", "block": "", "message": "the chips are the run's chips but not in the run's order"})
    return {"verdict": "FAIL" if problems else "PASS", "problems": problems, "untraced": untraced, "chip_removed": bool(removed), "removed": removed, "lines": lines}


def save_draft(root, run_id, blocks, verdict):
    """Writes draft_text.json and draft_text.txt (LF) into a NEW folder <root>/drafts/<run_id>/edit_<n>; never into a run folder. Returns the folder relative to root."""
    base = Path(root) / "drafts" / run_id
    base.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        folder = base / f"edit_{n}"
        try:
            folder.mkdir()
            break
        except FileExistsError:
            n += 1
    body = {"run_id": run_id, "verdict": verdict["verdict"], "problems": verdict["problems"], "chip_removed": verdict["chip_removed"], "blocks": blocks}
    (folder / "draft_text.json").write_text(json.dumps(body, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    (folder / "draft_text.txt").write_text("\n".join(verdict["lines"]) + "\n", encoding="utf-8", newline="\n")
    return str(folder.relative_to(root)).replace("\\", "/")
