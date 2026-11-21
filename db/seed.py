"""Idempotently seed a local administrator from explicit environment values."""
import asyncio
import os

from passlib.context import CryptContext
from sqlalchemy import select

from app.db import Session, User


async def main():
    email = os.environ.get("SEED_ADMIN_EMAIL")
    password = os.environ.get("SEED_ADMIN_PASSWORD")
    if not email or not password or len(password) < 10:
        raise SystemExit("Set SEED_ADMIN_EMAIL and SEED_ADMIN_PASSWORD (10+ chars)")
    async with Session() as db:
        user = await db.scalar(select(User).where(User.email == email.lower()))
        if user:
            user.role = "admin"
        else:
            hashed = CryptContext(schemes=["bcrypt"]).hash(password)
            db.add(User(email=email.lower(), password_hash=hashed, role="admin"))
        await db.commit()
    print(f"Seeded administrator {email.lower()}")


if __name__ == "__main__":
    asyncio.run(main())
