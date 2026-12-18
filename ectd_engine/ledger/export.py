"""Writes the signed export package (docx + manifest.json) and later proves it is still exactly what was signed (verify --export)."""
import hashlib
import json
from pathlib import Path

from ectd_engine.ledger import core
from ectd_engine.ledger import run as ledger_run

MANIFEST = "manifest.json"
FORMAT = "ectd-signed-export-1"

# Reason codes of `verify --export` (each planted case in tests/test_api_signoff.py has its own).
NO_MANIFEST = "EXPORT_NO_MANIFEST"
MANIFEST_BAD = "EXPORT_MANIFEST_BAD"
FILE_MISSING = "EXPORT_FILE_MISSING"
FILE_CHANGED = "EXPORT_FILE_CHANGED"
EXTRA_FILE = "EXPORT_EXTRA_FILE"
ROW_MISSING = "EXPORT_ROW_MISSING"
MANIFEST_CHANGED = "EXPORT_MANIFEST_CHANGED"
SIGNATURE_MISMATCH = "EXPORT_SIGNATURE_MISMATCH"
RUN_MISMATCH = "EXPORT_RUN_MISMATCH"      # T-107: folder name, EXPORT row (run_id, export_path) and manifest run_id do not all name the same run
# Order in which verify_export looks (the first that fails is the one reported): NO_MANIFEST, MANIFEST_BAD, chain/anchors (core reasons), FILE_MISSING, FILE_CHANGED, EXTRA_FILE,
# ROW_MISSING, RUN_MISMATCH (folder name), MANIFEST_CHANGED, RUN_MISMATCH (row's export_path), SIGNATURE_MISMATCH.
ALL_REASONS = (NO_MANIFEST, MANIFEST_BAD, FILE_MISSING, FILE_CHANGED, EXTRA_FILE, ROW_MISSING, RUN_MISMATCH, MANIFEST_CHANGED, SIGNATURE_MISMATCH)


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def plain_name(name):
    """A file name with no folder part, so a manifest can never point outside its own folder."""
    return isinstance(name, str) and bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name and ":" not in name and name != MANIFEST


def manifest_bytes(manifest):
    """The exact bytes of manifest.json (sorted keys, LF, ASCII), so the sha256 in the ledger is the sha256 of the file."""
    return (json.dumps(manifest, indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def build_manifest(run_id, signature_row, files):
    """The manifest of one signed export. `signature_row` = the SIGNATURE ledger row (seq, ts, actor, type, payload, prev, entry_hash, sig); `files` = {name: bytes}.
    It holds run id, signer id, meaning, UTC time, record sha256, the sha256 of every file and the ledger row (seq + entry hash) of the signature."""
    body = core.parse_payload_strict(signature_row[4])
    return {"format": FORMAT, "run_id": run_id, "signer_id": body["user_id"], "printed_name": body["printed_name"], "meaning": body["meaning"],
            "signed_at_utc": body["signed_at_utc"], "record_sha256": body["record_sha256"],
            "files": {name: sha_bytes(data) for name, data in sorted(files.items())},
            "ledger": {"signature_seq": signature_row[0], "signature_entry_hash": signature_row[6]}}


def write_export(root, run_id, files, manifest):
    """Write <root>/export/<run_id>/ with the files and manifest.json. NEVER overwrites: if the folder is already there, FileExistsError and nothing is touched.
    Returns (folder path, sha256 of manifest.json)."""
    for name in files:
        if not plain_name(name):
            raise core.LedgerError(f"export file name is not a plain file name: {name!r}")
    if not run_id or run_id.strip(".") == "" or "/" in run_id or "\\" in run_id:
        raise core.LedgerError(f"run id is not usable as a folder name: {run_id!r}")
    folder = Path(root) / "export" / run_id
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.mkdir()                                              # exist_ok stays False on purpose: an existing export folder is never written into
    for name, data in files.items():
        with open(folder / name, "xb") as fh:
            fh.write(data)
    data = manifest_bytes(manifest)
    with open(folder / MANIFEST, "xb") as fh:
        fh.write(data)
    return folder, sha_bytes(data)


def verify_export(conn, key, folder, table=core.DEFAULT_TABLE, anchors_dir=None):
    """Prove an export folder is what was signed: the chain is clean; the manifest is the one the EXPORT ledger row names; every file in the manifest has its recorded sha256 and no other file is there;
    the manifest points at a real SIGNATURE row (same signer, meaning, time, record hash and entry hash) and that record hash is the docx in the folder. Result.ok only if all of it holds."""
    folder = Path(folder)

    def bad(reason, message, seq=None):
        return core.Result(False, seq, reason, message)
    mpath = folder / MANIFEST
    if not folder.is_dir() or not mpath.is_file():
        return bad(NO_MANIFEST, f"no {MANIFEST} in {folder}")
    raw = mpath.read_bytes()
    try:
        manifest = json.loads(raw.decode("utf-8"))
        run_id, files, led = manifest["run_id"], manifest["files"], manifest["ledger"]
        wanted = (manifest["signer_id"], manifest["meaning"], manifest["signed_at_utc"], manifest["record_sha256"], led["signature_seq"], led["signature_entry_hash"])
        if not (isinstance(run_id, str) and isinstance(files, dict) and files and all(plain_name(n) and isinstance(h, str) for n, h in files.items())):
            raise ValueError("run_id or files have the wrong shape")
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        return bad(MANIFEST_BAD, f"{MANIFEST} cannot be read: {type(e).__name__}: {e}")
    res = core.verify(conn, key, table, anchors_dir)
    if not res.ok:
        return res
    for name, want in sorted(files.items()):
        p = folder / name
        if not p.is_file():
            return bad(FILE_MISSING, f"{name} is listed in the manifest but is not in the folder")
        if sha_bytes(p.read_bytes()) != want:
            return bad(FILE_CHANGED, f"{name} no longer has the sha256 written in the manifest (a byte changed)")
    extra = sorted(p.name for p in folder.iterdir() if p.name != MANIFEST and p.name not in files)
    if extra:
        return bad(EXTRA_FILE, f"files that are not in the manifest: {', '.join(extra)}")
    rows = core.fetch_rows(conn, table)
    mine = [r for r in rows if r[3] == ledger_run.EXPORT and (_body(r) or {}).get("run_id") == run_id]
    if not mine:
        return bad(ROW_MISSING, f"the ledger has no EXPORT row for run {run_id}")
    if folder.name != run_id:                                   # T-107: a package filed under another run's folder name
        return bad(RUN_MISMATCH, f"the folder is named {folder.name!r} but the manifest says run {run_id!r}", mine[-1][0])
    hit = [r for r in mine if (_body(r) or {}).get("manifest_sha256") == sha_bytes(raw)]
    if not hit:
        return bad(MANIFEST_CHANGED, f"{MANIFEST} is not the file the EXPORT row of run {run_id} names (edited, or replaced)", mine[-1][0])
    row = hit[-1]
    body = _body(row)
    if body.get("export_path") != f"export/{run_id}":           # T-107: the row must say this run's folder too
        return bad(RUN_MISMATCH, f"the EXPORT row says {body.get('export_path')!r}, not export/{run_id}", row[0])
    if body.get("signature_seq") != wanted[4] or body.get("signature_entry_hash") != wanted[5]:
        return bad(SIGNATURE_MISMATCH, "the EXPORT row and the manifest name different SIGNATURE rows", row[0])
    sig = next((r for r in rows if r[0] == wanted[4]), None)
    sbody = _body(sig) if sig else None
    if not sig or sig[3] != "SIGNATURE" or sig[6] != wanted[5] or not sbody:
        return bad(SIGNATURE_MISMATCH, f"ledger seq {wanted[4]} is not the SIGNATURE row the manifest names", wanted[4])
    if (sbody.get("run_id"), sbody.get("user_id"), sbody.get("meaning"), sbody.get("signed_at_utc"), sbody.get("record_sha256")) != (run_id, wanted[0], wanted[1], wanted[2], wanted[3]):
        return bad(SIGNATURE_MISMATCH, "the SIGNATURE row (run, signer, meaning, time, record hash) differs from the manifest", sig[0])
    if wanted[3] not in files.values():
        return bad(SIGNATURE_MISMATCH, "no file in the manifest has the record sha256 that was signed", sig[0])
    return core.Result(True, None, "", f"export of run {run_id} matches: {len(files)} file(s), manifest, EXPORT row {row[0]} and SIGNATURE row {sig[0]} agree", len(rows), len(core.read_anchors(anchors_dir)))


def _body(row):
    try:
        body = core.parse_payload_strict(row[4])
    except core.LedgerError:
        return None
    return body if isinstance(body, dict) else None
