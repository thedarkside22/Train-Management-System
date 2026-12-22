"""
create_admin.py - Create an admin account, or promote an existing user.

Public registration only creates staff accounts, so this is the only way to
make an admin. Run it where the database is reachable (same DATABASE_URL and
keys as the app):

    python create_admin.py --username admin --email admin@example.com --full-name "System Admin"
    python create_admin.py --username sara --promote      # existing user -> admin
    python create_admin.py --list                         # show current admins

The password is asked for at the prompt, or read from ADMIN_PASSWORD, so it
never ends up in the shell history.
"""

import argparse
import getpass
import os
import sys

from pydantic import ValidationError

from auth import hash_password
from database import Base, SessionLocal, engine
from models import User, UserRole
from schemas import UserRegister


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Create or promote an admin account.")
    parser.add_argument("--username")
    parser.add_argument("--email")
    parser.add_argument("--full-name")
    parser.add_argument("--promote", action="store_true", help="make an existing user an admin")
    parser.add_argument("--list", action="store_true", help="list the admin accounts and exit")
    args = parser.parse_args(argv)

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if args.list:
            for u in db.query(User).filter(User.role == UserRole.ADMIN).order_by(User.id):
                print(f"{u.id}\t{u.username}\t{u.email}\tactive={u.is_active}\tcreated={u.created_at}")
            return 0

        if not args.username:
            parser.error("--username is required")

        existing = db.query(User).filter(User.username == args.username).first()
        if args.promote:
            if not existing:
                print(f"No user named '{args.username}'.", file=sys.stderr)
                return 1
            existing.role = UserRole.ADMIN
            db.commit()
            print(f"'{existing.username}' is now an admin.")
            return 0

        if existing:
            print(f"User '{args.username}' already exists. Use --promote to make them an admin.", file=sys.stderr)
            return 1
        if not args.email or not args.full_name:
            parser.error("--email and --full-name are required to create an account")

        password = os.getenv("ADMIN_PASSWORD") or getpass.getpass("Password: ")
        try:
            # Same rules as public registration (length, strength, email format).
            data = UserRegister(username=args.username, email=args.email,
                                password=password, full_name=args.full_name)
        except ValidationError as e:
            for err in e.errors():
                print(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}", file=sys.stderr)
            return 1
        if db.query(User).filter(User.email == data.email).first():
            print(f"Email '{data.email}' is already registered.", file=sys.stderr)
            return 1

        db.add(User(username=data.username, email=data.email,
                    hashed_password=hash_password(data.password),
                    full_name=data.full_name, role=UserRole.ADMIN))
        db.commit()
        print(f"Admin '{data.username}' created.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
