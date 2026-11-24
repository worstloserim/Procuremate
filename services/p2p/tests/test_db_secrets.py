"""Rule 8: database errors must not carry PAN, GSTIN or emails into logs.
The DBAPIError handler logs the error text, and SQLAlchemy puts the SQL parameters in that text
unless the engine is created with hide_parameters=True (app/db.py)."""
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import build_engine, engine
from app.settings import get_settings

PAN = "ABCDE1234F"
EMAIL = "secret.person@vendor.example"


def test_app_engine_hides_parameters():
    assert engine.sync_engine.hide_parameters is True


@pytest.mark.asyncio
async def test_database_error_text_has_no_pan_or_email():
    test_engine = build_engine(get_settings())
    code = f"HIDE-{uuid.uuid4().hex[:6].upper()}"
    insert = text("INSERT INTO vendors (vendor_code, name, pan, quote_email) VALUES (:c, 'X', :pan, :email)")
    try:
        async with test_engine.connect() as conn:
            outer = await conn.begin()
            try:
                await conn.execute(insert, {"c": code, "pan": PAN, "email": EMAIL})
                with pytest.raises(IntegrityError) as error:     # same vendor_code again
                    await conn.execute(insert, {"c": code, "pan": PAN, "email": EMAIL})
            finally:
                await outer.rollback()                            # nothing stays in the database
    finally:
        await test_engine.dispose()
    message = str(error.value)
    assert "vendors_vendor_code_key" in message or "duplicate key" in message
    assert PAN not in message and EMAIL not in message
    assert "SQL parameters hidden" in message
