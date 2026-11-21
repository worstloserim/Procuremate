"""Identity command-line tasks.

Run from services\\identity:
    python -m app.cli create-admin --email you@company.com --name "Your Name"
    python -m app.cli create-user  --email ravi@company.com --name "Ravi" --role employee
"""
import argparse
import asyncio
import getpass
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, engine
from app.models import User
from app.services.admin_service import AdminError, create_user

CliError = AdminError  # one error type for CLI and API


async def create_admin(session: AsyncSession, *, email: str, full_name: str, password: str) -> User:
    """First admin: finance_admin role."""
    return await create_user(
        session, email=email, full_name=full_name, password=password, role_keys=["finance_admin"]
    )


def ask_password() -> str:
    first = getpass.getpass("Password (type karo, dikhega nahi): ")
    second = getpass.getpass("Dobara wahi password: ")
    if first != second:
        raise AdminError(422, "mismatch", "Dono password alag hain.")
    return first


async def run_create(email: str, full_name: str, role_keys: list[str], department: str | None) -> None:
    password = ask_password()
    try:
        async with SessionLocal() as session:
            async with session.begin():
                user = await create_user(
                    session, email=email, full_name=full_name, password=password,
                    role_keys=role_keys, department=department,
                )
        print(f"User bana: {user.email} | roles: {', '.join(sorted(set(role_keys)))} | id {user.id}")
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="first finance_admin")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", required=True)
    user = commands.add_parser("create-user", help="user with one or more roles")
    user.add_argument("--email", required=True)
    user.add_argument("--name", required=True)
    user.add_argument("--role", action="append", required=True)
    user.add_argument("--department", default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == "create-admin":
            asyncio.run(run_create(args.email, args.name, ["finance_admin"], None))
        else:
            asyncio.run(run_create(args.email, args.name, args.role, args.department))
    except AdminError as error:
        print(f"Galti: {error.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
