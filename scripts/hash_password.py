"""Make the DASH_PASSWORD_HASH value for the web login.

    python scripts/hash_password.py

Asks for the password twice without echoing it and prints only the hash.
Put the printed line's value in the server's settings file; never commit it.
"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.web.auth import hash_password  # noqa: E402


def main() -> int:
    first = getpass.getpass("Password: ")
    if len(first) < 12:
        print("Use at least 12 characters.", file=sys.stderr)
        return 1
    if first != getpass.getpass("Again: "):
        print("The two entries differ.", file=sys.stderr)
        return 1
    print(hash_password(first))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
