import asyncio
from sqlalchemy import text
from app.db import engine

async def main():
    async with engine.begin() as c:
        r = await c.execute(text(
            "UPDATE conversations SET status='active', archived_at=NULL WHERE status='archived'"))
        print("reactivated:", r.rowcount)
    await engine.dispose()

asyncio.run(main())
