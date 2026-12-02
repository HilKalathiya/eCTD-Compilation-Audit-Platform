"""Command line for the API: `adduser` (makes a user, asks for the password twice, never in the command) and `serve` (binds to 127.0.0.1 only)."""
import argparse
import getpass
import sys

from ectd_engine.api import users

HOST = "127.0.0.1"          # fixed: there is no option to listen on another address
PORT = 8087


def build_parser():
    p = argparse.ArgumentParser(prog="python -m ectd_engine.api", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("adduser", help="create a signing user (password is typed at a hidden prompt)")
    a.add_argument("--user-id", required=True)
    a.add_argument("--name", required=True, help="printed name, written next to every signature")
    sv = sub.add_parser("serve", help=f"start the API on http://{HOST}:{PORT} (this computer only)")
    sv.add_argument("--port", type=int, default=PORT)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "adduser":
        from ectd_engine.db import postgres
        pw = getpass.getpass("Password (min %d characters): " % users.MIN_PASSWORD)
        if pw != getpass.getpass("Password again: "):
            print("ERROR: the two passwords differ", file=sys.stderr)
            return 2
        try:
            conn = postgres.connect()
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        try:
            users.add_user(conn, args.user_id, args.name, pw)
        except users.UserError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 2
        finally:
            conn.close()
        print(f"user {args.user_id} created")
        return 0
    import uvicorn
    from ectd_engine.api.app import create_app
    uvicorn.run(create_app(), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
