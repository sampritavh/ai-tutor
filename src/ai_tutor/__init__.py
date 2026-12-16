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
    u.add_argument("--grade", type=int, choices=range(1, 13), metavar="1-12", help="school grade (students only)")
    u.add_argument("--pronoun", choices=["she", "he", "they"], help="how the tutor refers to the child (students only)")
    sub.add_parser("scan", help="index new or changed textbook chapters")
    sub.add_parser("approve-all", help="make every pending chapter visible to the student")
    sub.add_parser("serve", help="run the web app")
    sub.add_parser("migrate-library", help="move first-version Grade 9 folders (math/, science/, advanced/) into Class9/")
    sub.add_parser("check-content", help="check the prompts and teaching data in content/ (and your overrides)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import db

    db.init()

    if args.cmd == "add-user":
        from . import auth

        name, grade = args.username.lower(), args.grade
        if args.role == "student" and grade is None:
            with db.tx() as conn:  # a password reset keeps the grade she already has
                row = conn.execute("SELECT grade FROM users WHERE username = ?", (name,)).fetchone()
            grade = row["grade"] if row else None
            if grade is None:
                raise SystemExit("New students need a grade, e.g. --grade 4")
        pw = getpass.getpass(f"Password for {args.username}: ")
        if len(pw) < 8 or pw != getpass.getpass("Again: "):
            raise SystemExit("Passwords must match and be at least 8 characters.")
        auth.upsert_user(name, args.role, pw, grade, args.pronoun if args.role == "student" else None)
        print(f"Saved {args.role} '{name}'" + (f" (Grade {grade})." if args.role == "student" else "."))
    elif args.cmd == "scan":
        from . import ingest

        print(ingest.scan())
    elif args.cmd == "approve-all":
        with db.tx() as conn:
            n = conn.execute("UPDATE books SET status = 'approved' WHERE status = 'pending'").rowcount
        print(f"Approved {n} chapters.")
    elif args.cmd == "migrate-library":
        from . import ingest

        moved = ingest.migrate_library()
        print("\n".join(moved) if moved else "Nothing to move: the library already uses Class<N>/<subject>/.")
    elif args.cmd == "check-content":
        from . import content
        from .config import config

        content.check()
        print(f"Content OK: {config.content_dir}" + (f" with overrides from {config.data_dir / 'content'}"
                                                     if (config.data_dir / "content").is_dir() else ""))
    elif args.cmd == "serve":
        import uvicorn

        from .config import config

        uvicorn.run("ai_tutor.app:app", host=config.host, port=config.port, proxy_headers=False, log_level="info")
