# Dossier view (T-089, C4.5)

**Local demo, not a validated system.** One web page that shows the dossier as a tree. It uses only `GET /dossier` of the local API (docs/API.md). It has no editing and no evidence panel yet (C4.6, C4.7).

## In plain words
Each row is a Module, a section (2.3, 3.2.P.5 ...) or the newest run of a section. Each row shows:
- **Status chip:** `Blocked`, `Needs review` or `Approved`. Rows are sorted blockers first (Blocked, then Needs review, then Approved) at every level.
- **Proof bar:** numbers traced to a source / numbers in the document, e.g. `65/66 (98.5%)`.
- **Checks:** checks passed / checks run, e.g. `10/11`.
- **Owner:** printed name of the last `author` or `approve` signer, else `unassigned`.
- **Blockers:** reason codes, e.g. `UNTRACED_NUMBERS`.

A parent shows the worst status of its children and the summed scores.

## Who works out what
Python only (`ectd_engine/api/dossier.py`). The page never adds, divides or rounds: it prints the strings the API sends and uses the API's percent text as the bar width. All values are strings, no floats.

| Status | Rule (newest run of the section) |
|---|---|
| BLOCKED | `verify --run` fails (edited docx, failed or unfinished run ...), or any validator gate failed (`GATE_B_FAILED` ...), or the cross-check failed (`CROSSCHECK_FAIL`), or a number is not traced (`UNTRACED_NUMBERS`) |
| NEEDS_REVIEW | verified, nothing blocked, but no valid `approve` signature for the current docx (`/approval` is false) |
| APPROVED | `/approval` is true |

- Proof score = `traced / traced_total` of the run's CROSSCHECK event (runs without a source trace use matched / checked numbers). Percent = exact Decimal, one place, half-up; no numbers = `n/a`.
- Checks = gates passed + cross-check passed + `verify --run` passed, out of (number of gates + 2).
- Which section a run belongs to: from the rendered file name (`M23.docx` = 2.3). Only the 2.3 writer exists today, so only Module 2 / 2.3 appears. Module 3 sections show up when their writers write runs (add the file stem to `SECTION_OF_STEM` in `dossier.py`).

## Start it
```
python -m ectd_engine.api serve                  # the API, http://127.0.0.1:8087 (Postgres and the ledger key needed, see docs/API.md)
npm --prefix web ci                              # once: install the pinned packages from package-lock.json
npm --prefix web run dev                         # the page, http://127.0.0.1:5173
```
Other commands: `npm --prefix web run test` (Vitest), `npm --prefix web run build`, `npm --prefix web run lint` (type check). The API base can be changed with `VITE_API_BASE` (default `http://127.0.0.1:8087`).

The API allows cross-origin reads (CORS) only from `http://127.0.0.1:5173` and `http://localhost:5173`, GET only.

## Limits, said plainly
- No login on the read calls (localhost only), same as the rest of the API.
- Status reflects the newest run per section only; older runs are not listed.
- The page does not refresh by itself: reload it after a run or a signature.
- `npm ci` runs the install scripts of the pinned packages; `package-lock.json` is committed so the same versions come every time.
