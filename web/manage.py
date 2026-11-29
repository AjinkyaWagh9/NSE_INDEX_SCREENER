"""Admin command line, run on the server:

    python -m web.manage create-admin <username>
    python -m web.manage reset-password <username>
    python -m web.manage list-admins
    python -m web.manage gen-key          # prints a new TOKEN_ENC_KEY
"""
import argparse
import getpass
import sys

from cryptography.fernet import Fernet

from web.auth import AuthError, AuthService
from web.db import Database
from web.settings import Settings


def _prompt_password() -> str:
    pw = getpass.getpass("New password (min 12 characters): ")
    if pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match")
    return pw


def main(argv=None, *, prompt=_prompt_password, out=print) -> int:
    parser = argparse.ArgumentParser(prog="python -m web.manage")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("create-admin", "reset-password"):
        sub.add_parser(name).add_argument("username")
    sub.add_parser("list-admins")
    sub.add_parser("gen-key")
    args = parser.parse_args(argv)

    if args.cmd == "gen-key":
        out(Fernet.generate_key().decode())
        return 0

    settings = Settings.from_env()
    db = Database(settings.data_dir / "app.db")
    auth = AuthService(db)
    try:
        if args.cmd == "create-admin":
            auth.create_admin(args.username, prompt())
            out(f"Created admin '{args.username.strip().lower()}'")
        elif args.cmd == "reset-password":
            auth.set_password(args.username, prompt())
            out(f"Password reset for '{args.username.strip().lower()}'")
        else:
            for name in auth.list_admins():
                out(name)
    except AuthError as e:
        out(f"Error: {e}")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
