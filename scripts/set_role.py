"""
Give an account a role (Phase 4). The way to make the FIRST admin: the API
only lets an admin change roles, so someone has to start the chain.

    python -m scripts.set_role demo@devjourney.app ADMIN
    python -m scripts.set_role editor@example.com EDITOR
    python -m scripts.set_role someone@example.com LEARNER     (take a role away)

Needs database access (an operator on the server), not an API login. The
change is written to the audit log with an empty actor = "the system".
"""

import argparse
import asyncio
import sys

from app.models.enums import UserRole


async def set_role(email: str, role: UserRole) -> int:
    from sqlalchemy import select

    from app.core.database import SessionLocal, engine
    from app.models import AuditAction, User
    from app.services.audit import record

    async with SessionLocal() as session:
        user = (await session.scalars(select(User).where(User.email == email.strip().lower()))).first()
        if user is None:
            print(f"No account with the email {email!r}.", file=sys.stderr)
            await engine.dispose()
            return 1
        if user.role == role:
            print(f"{user.email} already has the role {role.value}.")
        else:
            before = user.role.value
            user.role = role
            record(
                session, None, AuditAction.ROLE_CHANGED, "user", str(user.id), before={"role": before}, after={"role": role.value}
            )
            await session.commit()
            print(f"{user.email}: {before} -> {role.value}")
    await engine.dispose()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("email")
    parser.add_argument("role", choices=[role.value for role in UserRole])
    arguments = parser.parse_args()
    sys.exit(asyncio.run(set_role(arguments.email, UserRole(arguments.role))))


if __name__ == "__main__":
    main()
