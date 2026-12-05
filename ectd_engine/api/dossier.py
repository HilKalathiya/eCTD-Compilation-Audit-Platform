"""Builds the dossier tree (Module > section > latest run) for GET /dossier: status, proof score, checks, owner and blockers, all computed from the ledger and the run files."""
from decimal import ROUND_HALF_UP, Decimal

from ectd_engine.ledger import core

# Only the 2.3 writer exists today. A run is placed by the stem of its rendered .docx; an unknown stem or a run with no RENDER goes to 2.3 too.
SECTION_OF_STEM = {"M23": "2.3"}
DEFAULT_SECTION = "2.3"              # only for a run that never reached RENDER (no file name to read)
UNMAPPED = "UNMAPPED"                # T-090: a rendered docx whose stem is not in SECTION_OF_STEM; shown with a blocker, newest such run wins
SECTION_TITLES = {"2.3": "Quality overall summary", UNMAPPED: "run with an unknown document name"}
MODULE_TITLES = {"2": "Common technical document summaries", "3": "Quality"}
RANK = {"BLOCKED": 0, "NEEDS_REVIEW": 1, "APPROVED": 2}        # lower = worse = shown first
UNASSIGNED = "unassigned"


def fraction(n, m):
    return f"{n}/{m}"


def split(text):
    a, b = text.split("/")
    return int(a), int(b)


def percent(n, m):
    """'98.5%' from whole numbers (Decimal, half-up). No total = 'n/a'."""
    if m == 0:
        return "n/a"
    return f"{(Decimal(n) * 100 / Decimal(m)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}%"


def section_of(events):
    """Section id for a run, from the rendered docx file name."""
    for e in events:
        if e[3] == "RENDER":
            path = str(e[4].get("docx_path", ""))
            stem = path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            return SECTION_OF_STEM.get(stem, UNMAPPED)      # T-090: an unknown file name is never guessed to be 2.3
    return DEFAULT_SECTION


def last_body(events, kind):
    found = [e[4] for e in events if e[3] == kind]
    return found[-1] if found else None


def proof_numbers(crosscheck):
    """(traced, total) numbers of the run: the source trace if the run has one, else the cross-check matches. Whole numbers only."""
    if not crosscheck:
        return 0, 0
    if "traced" in crosscheck and "traced_total" in crosscheck:
        return int(crosscheck["traced"]), int(crosscheck["traced_total"])
    checked = int(crosscheck.get("html_checked", 0)) + int(crosscheck.get("docx_checked", 0))
    matched = int(crosscheck.get("html_matched", 0)) + int(crosscheck.get("docx_matched", 0))
    return matched, checked


def owner_of(events):
    """Printed name of the last author/approve signature of the run, else 'unassigned'."""
    names = [e[4].get("printed_name") for e in events if e[3] == "SIGNATURE" and e[4].get("meaning") in ("author", "approve") and e[4].get("printed_name")]
    return names[-1] if names else UNASSIGNED


def node(node_id, label, kind, status, proof, checks, owner, blockers, children=None, run_id=None):
    n, m = proof
    c, d = checks
    return {"id": node_id, "label": label, "kind": kind, "status": status, "proof_score": fraction(n, m), "proof_percent": percent(n, m),
            "checks": fraction(c, d), "owner": owner, "blockers": blockers, "run_id": run_id, "children": children or []}


def rollup(children):
    """Worst status, summed proof and checks, union of blocker codes."""
    ordered = sorted(children, key=lambda c: (RANK[c["status"]], c["id"]))
    pn = pm = cn = cm = 0
    blockers = set()
    for c in ordered:
        a, b = split(c["proof_score"])
        e, f = split(c["checks"])
        pn, pm, cn, cm = pn + a, pm + b, cn + e, cm + f
        blockers.update(c["blockers"])
    status = ordered[0]["status"] if ordered else "APPROVED"
    return ordered, status, (pn, pm), (cn, cm), sorted(blockers)


def run_node(run_id, events, verify, approved):
    """The leaf for one run. `verify` = verify_result dict, `approved` = bool from the approval rule."""
    blockers = []
    if not verify["ok"]:
        blockers.append(verify["reason"] or "VERIFY_FAILED")
    validator = last_body(events, "VALIDATOR")
    gates = (validator or {}).get("gates", {})
    for g in sorted(gates):
        if gates[g] == "fail":
            blockers.append(f"GATE_{g.upper()}_FAILED")
    cross = last_body(events, "CROSSCHECK")
    cross_ok = bool(cross) and cross.get("result") == "PASS"
    if cross is not None and not cross_ok:
        blockers.append("CROSSCHECK_FAIL")
    traced, total = proof_numbers(cross)
    if traced < total:
        blockers.append("UNTRACED_NUMBERS")
    passed = sum(1 for g in gates.values() if g == "pass") + int(cross_ok) + int(verify["ok"])
    blockers = sorted(set(blockers))
    if blockers:
        status = "BLOCKED"
    elif approved:
        status = "APPROVED"
    else:
        status = "NEEDS_REVIEW"
    return node(run_id, run_id, "run", status, (traced, total), (passed, len(gates) + 2), owner_of(events), blockers, run_id=run_id)


def build(conn, key, settings, approval_state, verify_result):
    """The whole tree. approval_state / verify_result are the API's own functions (passed in so this file does not import app.py)."""
    by_run, starts = {}, {}
    for r in core.fetch_rows(conn, settings.table):
        body = core.parse_payload_strict(r[4])
        rid = body.get("run_id") if isinstance(body, dict) else None
        if not rid:
            continue
        by_run.setdefault(rid, []).append((r[0], r[1], r[2], r[3], body))
        if r[3] == "RUN_START":
            starts[rid] = r[0]
    latest = {}                                             # section id -> run id of its newest RUN_START
    for rid in sorted(starts, key=starts.get):
        latest[section_of(by_run[rid])] = rid
    modules = {}
    for sec, rid in latest.items():
        ev = by_run[rid]
        verify = verify_result(conn, key, rid, settings)
        approved = approval_state(conn, key, rid, settings)["approved"]
        leaf = run_node(rid, ev, verify, approved)
        if sec == UNMAPPED:
            leaf["blockers"] = sorted(set(leaf["blockers"]) | {"UNMAPPED_SECTION"})
            leaf["status"] = "BLOCKED"
        kids, status, proof, checks, blockers = rollup([leaf])
        sec_node = node(sec, f"{sec} {SECTION_TITLES.get(sec, '')}".strip(), "section", status, proof, checks, leaf["owner"], blockers, kids, run_id=rid)
        modules.setdefault(UNMAPPED if sec == UNMAPPED else sec.split(".")[0], []).append(sec_node)
    tree = []
    for mod, secs in modules.items():
        kids, status, proof, checks, blockers = rollup(secs)
        label = "Unmapped runs" if mod == UNMAPPED else f"Module {mod} {MODULE_TITLES.get(mod, '')}".strip()
        tree.append(node(f"M{mod}", label, "module", status, proof, checks, None, blockers, kids))
    tree.sort(key=lambda m: (RANK[m["status"]], m["id"]))
    return tree
