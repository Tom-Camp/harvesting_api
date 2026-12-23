"""Runs the migration on SQLite; the statements it uses are the same on Postgres."""

import importlib.util
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_PATH = Path(__file__).parent.parent / "alembic/versions/d4b7e1f2a963_lowercase_emails.py"


@pytest.fixture
def conn() -> Iterator[sa.Connection]:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(sa.text('CREATE TABLE "user" (id TEXT, email TEXT UNIQUE, created_at TEXT)'))
        for table in ("siteinvitation", "gardeninvitation"):
            connection.execute(sa.text(f"CREATE TABLE {table} (invited_email TEXT)"))
            connection.execute(sa.text(f"INSERT INTO {table} VALUES ('Guest@Example.com')"))  # noqa: S608
        yield connection
    engine.dispose()


@pytest.fixture
def migration(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("lowercase_emails", _PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The real context only exists while the alembic command runs.
    monkeypatch.setattr(module.context, "is_offline_mode", lambda: False, raising=False)
    return module


def _add_user(conn: sa.Connection, user_id: str, email: str) -> None:
    conn.execute(sa.text('INSERT INTO "user" VALUES (:id, :email, :id)'), {"id": user_id, "email": email})


def test_upgrade_lowercases_emails_and_makes_them_unique(conn: sa.Connection, migration: ModuleType):
    _add_user(conn, "1", "Bob@Example.com")
    _add_user(conn, "2", "alice@example.com")

    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()

    emails = conn.execute(sa.text('SELECT email FROM "user" ORDER BY id')).scalars().all()
    assert emails == ["bob@example.com", "alice@example.com"]
    for table in ("siteinvitation", "gardeninvitation"):
        invited = conn.execute(sa.text(f"SELECT invited_email FROM {table}")).scalar_one()  # noqa: S608
        assert invited == "guest@example.com"
    with pytest.raises(sa.exc.IntegrityError):
        _add_user(conn, "3", "BOB@example.com")


def test_upgrade_stops_if_accounts_differ_only_by_case(conn: sa.Connection, migration: ModuleType):
    _add_user(conn, "1", "Bob@Example.com")
    _add_user(conn, "2", "bob@example.com")
    _add_user(conn, "3", "alice@example.com")

    with (
        Operations.context(MigrationContext.configure(conn)),
        pytest.raises(RuntimeError, match=r"again: 1, 2$") as error,
    ):
        migration.upgrade()

    assert "bob" not in str(error.value).lower()
    assert (
        conn.execute(sa.text("SELECT email FROM \"user\" WHERE id = '1'")).scalar_one() == "Bob@Example.com"
    )
