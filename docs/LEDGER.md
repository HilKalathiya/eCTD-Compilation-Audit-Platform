# Ledger (T-080, C4.1): a tamper-evident logbook

**Read this first: this is a local stand-in for a real key service (KMS). It is NOT a validated system.** It shows the idea of a Part 11 style audit trail and catches edits, deletes and reordering. It has not gone through any validation (IQ/OQ/PQ), and nothing here is a legal electronic record or signature.

## In plain words
Every event is one row. Each row carries the SHA-256 fingerprint of the row before it, so changing one row breaks every row after it. Each row is also signed with a secret key (HMAC-SHA256) that is **not in the database**. A database admin can edit rows, but cannot make a matching signature without the key. A few **anchor files** pin the chain from outside the database, so cutting off the end of the chain is noticed too.

## What is stored
Table `ledger_entries(seq, ts, actor, event_type, payload, prev_hash, entry_hash, sig)`.
- `payload` is canonical JSON text (sorted keys, no spaces). **Floats are refused** (write numbers as strings, ints, or Decimal; Decimal is stored as a string).
- `entry_hash = SHA-256(prev_hash + canonical JSON of seq, ts, actor, event_type, payload)`. The first row (seq 1, event `genesis`) uses 64 zeros as `prev_hash`.
- `sig = HMAC-SHA256(key, entry_hash)`, standard library only.
- A database trigger refuses UPDATE, DELETE and TRUNCATE. An admin can switch a trigger off, so the trigger is a speed bump; the hashes, key and anchors are the real protection.

## Key and anchors (both outside the database)
- Key: `%USERPROFILE%\.ectd_keys\ledger.key` (change it with env `ECTD_LEDGER_KEY_FILE` or `--key-file`). Made once by `init`, never printed, never replaced. The code refuses a key path inside the repository. Do not commit it; losing it means old rows can no longer be verified.
- Anchors: `ledger_anchors/<seq>.json` = `seq`, `entry_hash`, key fingerprint (never the key). Made with exclusive-create and set read-only; the program refuses to overwrite one. `init` writes the genesis anchor; `anchor` pins the newest row (and only after the whole chain verifies).

## Commands
```
python -m ectd_engine.ledger init                                   # key (once), table, genesis row + anchor
python -m ectd_engine.ledger append --actor X --type Y --payload "{\"k\":\"v\"}"
python -m ectd_engine.ledger anchor
python -m ectd_engine.ledger verify                                 # exit 0 only if all clean
```
Options for trying it on a throw-away table: `--table NAME --anchors DIR --key-file FILE`.
`verify` checks, in order for each row: seq has no gap or reorder, `prev_hash` links, payload has no float, hash matches, signature matches; then every anchor matches its row and the key. It prints the first bad seq and a reason, and exits 1. Exit 2 = it could not run (database down, key missing).

## Reasons verify can give (each planted case in `tests/test_ledger.py` has its own)
| Planted error | Reason |
|---|---|
| (a) one payload edited | `HASH_MISMATCH` |
| (b) payload edited and hash recomputed without the key | `SIGNATURE_MISMATCH` |
| (c) a middle row deleted | `SEQ_GAP_OR_ORDER` |
| (d) tail deleted past an anchor | `ANCHOR_ROW_MISSING` |
| (e) two rows swapped | `PREV_HASH_BROKEN` |
| (f) wrong key | `WRONG_KEY` (the anchors carry the key fingerprint; checked before the rows) |
| (g) anchor overwritten / edited | refused by the program; a forced edit gives `ANCHOR_MISMATCH` |
| (h) float in payload | refused on write; a row written behind the program's back gives `BAD_PAYLOAD` |

Also tested: a clean chain of 1000 rows passes; no anchors, an empty ledger, and a damaged chain at `anchor` time all fail.

## Limits, said plainly
- Local stand-in for KMS, not a validated system (see top).
- Someone who has **both** the key file and database admin rights can rewrite the chain, and can also rewrite anchors if they can change read-only files. Real protection needs a key service and anchors stored somewhere the admin cannot reach.
- **Tail gap: closed per run, still open between runs.** Every run ends with RUN_END and an automatic anchor, so a finished run cannot lose its tail silently. Rows written after the newest anchor by other means (e.g. a bare `append`) can still be removed without notice until the next `anchor`.
- The tests use throw-away tables and a random key; the real `ledger_entries` table is only created by `init`.

## One run in the ledger (T-081, C4.2)
`python tools/demo_checkpoint_a.py --out <new folder> --mock --ledger` (needs `init` once; `--ledger` is opt-in so the demo still runs without a database). The console prints the run id. Every event carries `run_id`; payloads hold **hashes and counts, never document text**:
| Event | Holds |
|---|---|
| RUN_START | code commit, input CSV sha256, mock/real, model |
| FACTS_LOADED | fact count, hash of the sorted (fact id, value) pairs |
| GRAPH_WRITTEN | nodes (facts in the snapshot), edges (slot-to-fact links of the writer units), snapshot sha256 |
| WRITER_CALL (one per draft) | model (`mock` for mock runs), sha256 of the frozen prompt file `m23_prompt4.py`, sha256 of the draft, attempt n, unit, passed |
| VALIDATOR | gates a-i each pass/fail (fail = fired on the last draft of a unit), rejections per gate, counts |
| RENDER | html and docx path + sha256 |
| CROSSCHECK | PASS/FAIL, numbers checked/matched, traced n of total |
| HUMAN_ACTION | actor = the person, action, file sha256, result. Written by `--check-docx FILE --kit KIT --ledger --ledger-run ID --actor NAME`; anchored at once |
| RUN_END | status COMPLETED or FAILED, then an automatic anchor |

A run that stops midway still writes RUN_END status FAILED (try/finally) and is anchored.

`python -m ectd_engine.ledger verify --run <id>` = full chain verify, plus: events present and in this order (RUN_START, FACTS_LOADED, GRAPH_WRITTEN, WRITER_CALL..., VALIDATOR, RENDER, CROSSCHECK, RUN_END; HUMAN_ACTION anywhere), exactly one RUN_END with status COMPLETED, an anchor at or after RUN_END, every WRITER_CALL prompt hash equal to the frozen prompt file on disk now, and the html and docx on disk equal to the RENDER hashes. Exit 0 only if all hold.

| Planted case (tests/test_ledger_run.py) | Reason |
|---|---|
| (a) run without a CROSSCHECK row (a row deleted behind the back gives `SEQ_GAP_OR_ORDER` from the chain check) | `RUN_EVENT_MISSING` |
| (b) RUN_END and its anchor removed | `RUN_NOT_ENDED` (anchor kept: `ANCHOR_ROW_MISSING`; RUN_END kept, anchor file removed: `RUN_NOT_ANCHORED`) |
| (c) WRITER_CALL prompt hash differs from the frozen file | `PROMPT_HASH_MISMATCH` |
| (d) docx edited after the run | `RENDER_MISMATCH` |
| (e) run stopped midway | `RUN_INCOMPLETE` (status FAILED) |
| (f) a second RUN_END injected | `RUN_END_DUPLICATE` |

### Clean-up (T-082)
- **Relative paths.** RENDER stores `html_path` / `docx_path` relative to the repo root with forward slashes (for a run folder outside the repo: relative to the folder that holds `--out`), so the logbook never leaks drive letters or your user folder. `verify --run` resolves them from the repo root (`--root DIR` to change it). Rows written by T-081 hold absolute paths; they are append-only, stay as they are, and `verify` still reads them.
- **Missing input.** RUN_START is written before the input file is trusted. A missing or unreadable CSV gives RUN_START with `input_csv_sha256` = `MISSING`, then RUN_END `FAILED`, one plain error line, exit 1, no traceback. `verify --run` then says `RUN_INCOMPLETE`.
- **`ledger_anchors/` is committed to git.** Anchors are the outside witness: the database and the key sit on this PC, but git history (and GitHub's push timestamps) holds a second copy of each pinned hash that someone with only database rights cannot change. They hold a hash and a key fingerprint, never the key. Never commit the key.
- **Tamper tests touch copies only.** Every tamper test uses a throw-away table, key, anchor folder and output folder in a temp directory. `tests/test_ledger_run_safety.py` runs them and checks that every file under `evidence/` and `ledger_anchors/` has the same hash afterwards.

### Traces (T-086, C4.3)
A traced run writes one `TRACE` event just before `RUN_END` (path, sha256 and span count of `<out>/trace.jsonl`, trace id); `RUN_START` carries `trace: "yes"`. `verify --run` recomputes the hash and counts: `TRACE_MISSING`, `TRACE_MISMATCH`, `TRACE_COUNT_MISMATCH` (see docs/TRACING.md). Runs from T-081/T-082 have no trace and still verify.

### Line endings and the graph snapshot (T-088, C4.4 fix)
- **Every evidence file the code writes uses LF** (`newline="\n"`: html, json, jsonl, csv, md, txt, the console log). Python on Windows would otherwise write CRLF, and then the hash in the ledger is not the hash a fresh `git clone` gives. `.gitattributes` marks `*.jsonl`, `*.csv`, `data/**`, `evidence/**`, `ledger_anchors/**` as `-text` (git never converts them) and `*.docx` as binary.
- **`GRAPH_WRITTEN` now also holds `graph_path`** (relative, like RENDER), and `verify --run` re-hashes `graph_snapshot.json`: `GRAPH_MISMATCH` if it is missing or changed. Old rows have no path: `verify --run` looks next to the render folders and skips the check only if the file is not there.
- **Old evidence is not rewritten** (the ledger is append-only). The `graph_snapshot.json` files of the T-081, T-082 and T-086 mock runs were written with CRLF before T-088; the ledger holds the hash of the CRLF bytes, but git stored them with LF (they were added before `-text` was set). So `verify --run` passes on this computer (the working files still have CRLF) but would say `GRAPH_MISMATCH` for those three runs in a fresh clone. That is the known gap, listed in the test, not hidden.
- **`tests/test_evidence_hashes.py`** hashes `git cat-file --filters HEAD:<path>` (what a checkout writes) for every file the real ledger names (RENDER html and docx, TRACE, GRAPH_WRITTEN, the input CSV) and compares it with the ledger. Mismatches are allowed only on a fixed KNOWN list (`run id, kind`, reason "written with CRLF before T-088"); a new mismatch fails the test, and a KNOWN entry that now matches also fails (so the list cannot rot). The new run `evidence/T-088/mock1` must reproduce all five hashes with no exception.
- **Sign events (T-088):** `SIGN_FAILED` (user id, reason, attempt number) and `SIGN_LOCKED` (user id, reason, minutes) are written by the API for wrong passwords (see docs/API.md). They carry no `run_id`, never a password.

### Sign-off and the signed export (T-106, C4.9)
- **`SIGN_BLOCKED`** (`run_id, user_id, meaning, reasons`): `/sign` refused because a check is red (reason codes in docs/API.md). **`EXPORT`** (`run_id, export_path, manifest_sha256, signature_seq, signature_entry_hash`): the signed export package was written; anchored at once. Both carry a `run_id` but are not steps of the run, so `verify --run` leaves them out of its order check.
- **The package** `export/<run_id>/` holds the docx and `manifest.json` (sorted keys, LF): `format, run_id, signer_id, printed_name, meaning, signed_at_utc (UTC), record_sha256, files {name: sha256 of every file}, ledger {signature_seq, signature_entry_hash}`. The sha256 of `manifest.json` is in the `EXPORT` row, so the manifest cannot be edited without the ledger saying so. The folder is made with `mkdir` and files with `open(..., "xb")`: nothing existing is ever overwritten.
- **`python -m ectd_engine.ledger verify --export <folder>`** (with `--table/--anchors/--key-file` as always): exit 0 only if the chain and anchors are clean, every file in the manifest has its sha256, no other file is there, `manifest.json` is the file the `EXPORT` row names, and the manifest's signature row (signer, meaning, time, record hash, entry hash) is the real `SIGNATURE` row and its record hash is the docx in the folder. Exit 1 with a reason otherwise: `EXPORT_NO_MANIFEST`, `EXPORT_MANIFEST_BAD` (also a file name with a folder part), `EXPORT_FILE_MISSING`, `EXPORT_FILE_CHANGED` (one byte), `EXPORT_EXTRA_FILE`, `EXPORT_ROW_MISSING`, `EXPORT_MANIFEST_CHANGED`, `EXPORT_SIGNATURE_MISMATCH`, or the chain's own reason (`HASH_MISMATCH`, `ANCHOR_ROW_MISSING` ...). Exit 2 = it could not run, or `--run` and `--export` were both given.
- **Run binding (T-107):** the folder name, the manifest's `run_id` and the `EXPORT` row's `run_id` and `export_path` (`export/<run_id>`) must all name the same run, else `EXPORT_RUN_MISMATCH` (a package filed or copied under another run's folder name, or an EXPORT row that names another folder).
- **Which reason comes first** when several apply: `EXPORT_NO_MANIFEST`, `EXPORT_MANIFEST_BAD`, the chain's own reasons (`HASH_MISMATCH`, `ANCHOR_ROW_MISSING` ...), `EXPORT_FILE_MISSING`, `EXPORT_FILE_CHANGED`, `EXPORT_EXTRA_FILE`, `EXPORT_ROW_MISSING` (no EXPORT row for the manifest's run), `EXPORT_RUN_MISMATCH` (folder name), `EXPORT_MANIFEST_CHANGED`, `EXPORT_RUN_MISMATCH` (the row's `export_path`), `EXPORT_SIGNATURE_MISMATCH`. `EXPORT_ROW_MISSING` is reached when the EXPORT row and its anchor are both gone; `EXPORT_SIGNATURE_MISMATCH` with clean rows whose EXPORT row names another SIGNATURE row than the manifest (the tests build both by hand through `RunLedger`).
- **`DRAFT_SAVED`** (T-107; `run_id, draft_path, draft_sha256` of `draft_text.txt`, `blocks_sha256` of `draft_text.json`): written by the API after every real save (not a dry run). Not a step of the run, so `verify --run` leaves it out of its order check. The sign gate uses its place in the chain, not file times. If the row cannot be written the save answers 500 and the folder, having no row, blocks signing (`DRAFT_NOT_IN_LEDGER`). Drafts saved before T-107 have no row: they block until a card gives them one (nothing is written for them automatically).
- **A refusal for a run that does not verify (`RUN_VERIFY_FAILED` among the reasons) writes no ledger row**, because a new row cannot extend a chain that is already broken for that run (T-088 test: the row count does not change). It is written to the API log instead, as a WARNING that says "NO ledger row", with the user id, run id, the reason codes and their messages (never the password). Every other refusal writes a `SIGN_BLOCKED` row.
- **Limits:** `verify --export` does not re-run `verify --run` (it does not know where the run folder is); it proves the package, not the run.

Limits: events are written as the run goes, but the WRITER_CALL / VALIDATOR / GRAPH_WRITTEN rows are written right after the writer loop ends, not draft by draft. If the frozen prompt file is ever changed on purpose, old runs will fail `PROMPT_HASH_MISMATCH` (that is the point of "frozen"). Moving a run folder away from its base folder breaks the RENDER paths. E-signatures are in docs/API.md (T-087/T-088).
