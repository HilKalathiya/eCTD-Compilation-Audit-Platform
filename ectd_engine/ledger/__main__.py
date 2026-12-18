"""Command line for the ledger: init, append, anchor, verify (verify exits 0 only if all is clean)."""
import argparse
import json
import sys

from ectd_engine.ledger import core


def build_parser():
    p = argparse.ArgumentParser(prog="python -m ectd_engine.ledger", description=__doc__)
    p.add_argument("--table", default=core.DEFAULT_TABLE, help="ledger table (default ledger_entries)")
    p.add_argument("--anchors", default=None, help="anchor folder (default ledger_anchors/ in the repo)")
    p.add_argument("--key-file", default=None, help=f"key file (default: env {core.KEY_ENV}, else %%USERPROFILE%%\\.ectd_keys\\ledger.key)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create key (once), table, genesis row and its anchor")
    a = sub.add_parser("append", help="add one event")
    a.add_argument("--actor", required=True)
    a.add_argument("--type", required=True, dest="event_type")
    a.add_argument("--payload", default="{}", help="JSON object; no floats")
    sub.add_parser("anchor", help="pin the newest row in a write-once file (verifies first)")
    v = sub.add_parser("verify", help="check hashes, signatures, order and anchors")
    v.add_argument("--run", default=None, help="also check that this run is complete, in order, anchored, and its files unchanged")
    v.add_argument("--root", default=None, help="with --run: the folder the RENDER paths are relative to (default: the repo root)")
    v.add_argument("--export", default=None, help="check a signed export folder (export/<run_id>): its files, manifest.json and the ledger rows must all match (exit 1 with a reason if not)")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    from ectd_engine.db import postgres
    try:
        conn = postgres.connect()
    except Exception as e:  # DatabaseDown and friends: clear message, exit 2
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    try:
        if args.cmd == "init":
            row = core.init(conn, args.table, args.key_file, args.anchors)
            print(f"ledger ready: genesis seq {row[0]}, anchor written")
        elif args.cmd == "append":
            key = core.load_key(args.key_file)
            payload = json.loads(args.payload, parse_float=_refuse_decimal_point)
            row = core.append(conn, key, args.actor, args.event_type, payload, args.table)
            print(f"appended seq {row[0]}")
        elif args.cmd == "anchor":
            print(f"anchor written: {core.anchor(conn, args.table, args.key_file, args.anchors).name}")
        else:
            key = core.load_key(args.key_file)
            if args.export and args.run:
                print("ERROR: give --run or --export, not both", file=sys.stderr)
                return 2
            if args.export:
                from ectd_engine.ledger import export as ledger_export
                res = ledger_export.verify_export(conn, key, args.export, args.table, args.anchors)
            elif args.run:
                from ectd_engine.ledger import run as ledger_run
                res = ledger_run.verify_run(conn, key, args.run, args.table, args.anchors, base=args.root)
            else:
                res = core.verify(conn, key, args.table, args.anchors)
            if res.ok:
                print(f"OK: {res.rows} rows, {res.anchors} anchors, {res.message}")
                return 0
            where = f"seq {res.seq}" if res.seq is not None else "ledger"
            print(f"FAIL: first bad {where}: {res.reason}: {res.message}")
            return 1
        return 0
    except core.LedgerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    finally:
        conn.close()


def _refuse_decimal_point(text):
    raise core.LedgerError(f"number with a decimal point in payload: {text}")


if __name__ == "__main__":
    sys.exit(main())
