"""Identity command-line tasks.

Run from services\\identity:
    python -m app.cli create-admin --email you@company.com --name "Your Name"
    python -m app.cli create-user  --email ravi@company.com --name "Ravi" --role employee
    python -m app.cli set-hierarchy --email ravi@company.com --manager-email m@company.com --partner-email p@company.com
    python -m app.cli set-hierarchy --email ravi@company.com --no-manager
    python -m app.cli show-hierarchy --email ravi@company.com
"""
import argparse
import asyncio
import getpass
import sys

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal, engine
from app.models import User
from app.services import hierarchy_service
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


async def user_by_email(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))
    if user is None:
        raise AdminError(404, "not_found", f"No user with email {email.strip()}.")
    return user


async def set_hierarchy_by_email(
    session: AsyncSession, email: str, *,
    manager_email: str | None = None, no_manager: bool = False,
    partner_email: str | None = None, no_partner: bool = False,
) -> User:
    """CLI version of PUT /admin/users/{id}/hierarchy: same rules, actor 'cli'."""
    user = await user_by_email(session, email)
    manager = hierarchy_service.UNSET
    if no_manager:
        manager = None
    elif manager_email:
        manager = (await user_by_email(session, manager_email)).id
    partner = hierarchy_service.UNSET
    if no_partner:
        partner = None
    elif partner_email:
        partner = (await user_by_email(session, partner_email)).id
    return await hierarchy_service.set_hierarchy(session, user.id, manager_id=manager, partner_id=partner)


async def hierarchy_text(session: AsyncSession, email: str) -> str:
    user = await user_by_email(session, email)
    view = await hierarchy_service.hierarchy_view(session, user)

    def name(person: dict | None) -> str:
        return f"{person['full_name']} <{person['email']}>" if person else "-"

    return (f"{user.full_name} <{user.email}>\n"
            f"  reporting manager: {name(view['reporting_manager'])}\n"
            f"  reporting partner: {name(view['reporting_partner'])}\n"
            f"  is partner: {'yes' if view['is_partner'] else 'no'}")


async def run_set_hierarchy(args: argparse.Namespace) -> None:
    try:
        async with SessionLocal() as session:
            async with session.begin():
                await set_hierarchy_by_email(
                    session, args.email, manager_email=args.manager_email, no_manager=args.no_manager,
                    partner_email=args.partner_email, no_partner=args.no_partner,
                )
            print(await hierarchy_text(session, args.email))
    finally:
        await engine.dispose()


async def run_show_hierarchy(email: str) -> None:
    try:
        async with SessionLocal() as session:
            print(await hierarchy_text(session, email))
    finally:
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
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
    hierarchy = commands.add_parser("set-hierarchy", help="set or clear a user's manager / partner")
    hierarchy.add_argument("--email", required=True)
    manager = hierarchy.add_mutually_exclusive_group()
    manager.add_argument("--manager-email")
    manager.add_argument("--no-manager", action="store_true", help="clear the manager")
    partner = hierarchy.add_mutually_exclusive_group()
    partner.add_argument("--partner-email")
    partner.add_argument("--no-partner", action="store_true", help="clear the partner")
    show = commands.add_parser("show-hierarchy", help="show a user's manager and partner")
    show.add_argument("--email", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "create-admin":
            asyncio.run(run_create(args.email, args.name, ["finance_admin"], None))
        elif args.command == "create-user":
            asyncio.run(run_create(args.email, args.name, args.role, args.department))
        elif args.command == "set-hierarchy":
            if not (args.manager_email or args.no_manager or args.partner_email or args.no_partner):
                raise AdminError(422, "nothing_to_change",
                                 "Give --manager-email/--no-manager and/or --partner-email/--no-partner.")
            asyncio.run(run_set_hierarchy(args))
        else:
            asyncio.run(run_show_hierarchy(args.email))
    except AdminError as error:
        print(f"Galti: {error.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
