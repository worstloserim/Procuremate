from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from app.models import Base
from app.settings import SERVICE_DIR, get_settings


def migration_scripts() -> ScriptDirectory:
    """migrations/ folder ki saari migration files, alembic.ini ke zariye."""
    return ScriptDirectory.from_config(Config(str(SERVICE_DIR / "alembic.ini")))


def sync_database_url() -> str:
    # Alembic ka compare sync hai, isliye yahan asyncpg ki jagah psycopg.
    return get_settings().database_url.get_secret_value().replace("+asyncpg", "+psycopg")


def test_only_one_migration_head():
    heads = migration_scripts().get_heads()
    assert len(heads) == 1, f"Migration chain bant gayi hai, heads: {heads}"


def test_database_is_at_latest_migration():
    engine = create_engine(sync_database_url())
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_heads()
    finally:
        engine.dispose()
    latest = migration_scripts().get_heads()
    assert set(current) == set(latest), (
        f"DB {current} pe hai, latest {latest} hai. Chalao: alembic upgrade head"
    )


def test_models_match_database():
    engine = create_engine(sync_database_url())
    try:
        with engine.connect() as conn:
            diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    finally:
        engine.dispose()
    assert diffs == [], (
        "models.py aur database mein fark hai. Migration likhna bhool gaye?\n"
        + "\n".join(str(d) for d in diffs)
    )