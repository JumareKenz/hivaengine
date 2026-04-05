"""
Update user email to use .gov.ng domain for frontend compatibility.
"""
import asyncio
import sys
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

DATABASE_URL = "postgresql+asyncpg://hiva:hiva_secret@localhost:5432/chatbot_platform"

async def update_email():
    engine = create_async_engine(DATABASE_URL, echo=False)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    
    async with session_factory() as db:
        # Check if user exists
        result = await db.execute(
            text("SELECT id, name, contact_email FROM organizations WHERE slug = 'enrich-dlp'"),
        )
        user = result.first()
        
        if not user:
            print("[ERROR] User 'enrich-dlp' not found!")
            await engine.dispose()
            return False
        
        print(f"[FOUND] User: {user.name}")
        print(f"[CURRENT] Email: {user.contact_email}")
        
        # Update email to .gov.ng domain
        new_email = "admin@enrich.gov.ng"
        await db.execute(
            text("UPDATE organizations SET contact_email = :new_email WHERE id = :id"),
            {"new_email": new_email, "id": str(user.id)}
        )
        await db.commit()
        
        print(f"[UPDATED] Email changed to: {new_email}")
        
    await engine.dispose()
    return True

if __name__ == "__main__":
    success = asyncio.run(update_email())
    sys.exit(0 if success else 1)
