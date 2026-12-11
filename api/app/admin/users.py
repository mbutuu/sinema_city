"""Manage admin accounts from the command line. Passwords are typed (never passed as arguments,
which would land in shell history) or piped on stdin for scripts.

  python -m app.admin.users add --email manager@example.com --name "Amina" --role admin
  python -m app.admin.users add --email door@example.com --name "Kevin" --role staff --password-stdin < pw.txt
  python -m app.admin.users set-password --email door@example.com
  python -m app.admin.users deactivate --email door@example.com
  python -m app.admin.users list
"""

import argparse
import getpass
import sys

from sqlalchemy import text

from app.admin.auth import hash_password
from app.db import engine


def _password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    p1 = getpass.getpass("Password (12+ characters): ")
    p2 = getpass.getpass("Same again: ")
    if p1 != p2:
        sys.exit("The two passwords don't match.")
    return p1


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.admin.users")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("--email", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=["admin", "staff"], default="staff")
    add.add_argument("--password-stdin", action="store_true")
    add.add_argument("--replace", action="store_true", help="if the email exists, update name, role and password")
    sp = sub.add_parser("set-password")
    sp.add_argument("--email", required=True)
    sp.add_argument("--password-stdin", action="store_true")
    de = sub.add_parser("deactivate")
    de.add_argument("--email", required=True)
    sub.add_parser("list")
    a = ap.parse_args(argv)

    with engine.begin() as conn:
        if a.cmd == "list":
            for r in conn.execute(text("SELECT email, name, role, active, last_login_at FROM admin_users ORDER BY id")):
                print(f"{r.email:32} {r.name:20} {r.role:6} {'active' if r.active else 'off':7} last login {r.last_login_at or '-'}")
            return
        email = a.email.strip().lower()
        if a.cmd == "deactivate":
            n = conn.execute(text("UPDATE admin_users SET active = false WHERE email = :e"), {"e": email}).rowcount
            conn.execute(text("DELETE FROM admin_sessions WHERE admin_id IN (SELECT id FROM admin_users WHERE email = :e)"), {"e": email})
            print("Deactivated and signed out." if n else "No such user.")
            return
        try:
            h = hash_password(_password(a.password_stdin))
        except ValueError as e:
            sys.exit(str(e))
        if a.cmd == "set-password":
            n = conn.execute(text("UPDATE admin_users SET password_hash = :h WHERE email = :e"), {"h": h, "e": email}).rowcount
            conn.execute(text("DELETE FROM admin_sessions WHERE admin_id IN (SELECT id FROM admin_users WHERE email = :e)"), {"e": email})
            print("Password changed; existing sessions signed out." if n else "No such user.")
            return
        conflict = (
            "ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name, role = EXCLUDED.role, password_hash = EXCLUDED.password_hash, active = true"
            if a.replace else ""
        )
        try:
            conn.execute(
                text(f"INSERT INTO admin_users (email, name, role, password_hash) VALUES (:e, :n, CAST(:r AS admin_role), :h) {conflict}"),
                {"e": email, "n": a.name.strip(), "r": a.role, "h": h},
            )
        except Exception as e:  # unique violation without --replace
            sys.exit(f"Couldn't add {email}: {e.__class__.__name__}. Use --replace to update an existing account.")
        print(f"Saved {email} ({a.role}).")


if __name__ == "__main__":
    main()
