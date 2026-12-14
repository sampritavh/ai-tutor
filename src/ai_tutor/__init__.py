"""Study Buddy: a local, textbook-grounded tutor."""

import argparse
import getpass
import logging


def main() -> None:
    parser = argparse.ArgumentParser(prog="ai-tutor")
    sub = parser.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("add-user", help="create a user or reset their password")
    u.add_argument("username")
    u.add_argument("--role", choices=["student", "parent"], required=True)
    sub.add_parser("scan", help="index new or changed textbook chapters")
    sub.add_parser("approve-all", help="make every pending chapter visible to the student")
    sub.add_parser("serve", help="run the web app")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import db

    db.init()

    if args.cmd == "add-user":
        from . import auth

        pw = getpass.getpass(f"Password for {args.username}: ")
        if len(pw) < 8 or pw != getpass.getpass("Again: "):
            raise SystemExit("Passwords must match and be at least 8 characters.")
        auth.upsert_user(args.username.lower(), args.role, pw)
        print(f"Saved {args.role} '{args.username.lower()}'.")
    elif args.cmd == "scan":
        from . import ingest

        print(ingest.scan())
    elif args.cmd == "approve-all":
        with db.tx() as conn:
            n = conn.execute("UPDATE books SET status = 'approved' WHERE status = 'pending'").rowcount
        print(f"Approved {n} chapters.")
    elif args.cmd == "serve":
        import uvicorn

        from .config import config

        uvicorn.run("ai_tutor.app:app", host=config.host, port=config.port, proxy_headers=False, log_level="info")
