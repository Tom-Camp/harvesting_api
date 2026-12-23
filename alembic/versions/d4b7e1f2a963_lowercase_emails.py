"""lowercase_emails

Revision ID: d4b7e1f2a963
Revises: e21917a802b8
Create Date: 2026-12-22 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import context, op

# revision identifiers, used by Alembic.
revision: str = "d4b7e1f2a963"
down_revision: str | None = "e21917a802b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _reject_duplicates() -> None:
    """Stop before changing anything if two accounts differ only by email case: a person must choose which to keep."""
    rows = op.get_bind().execute(
        sa.text(
            'SELECT id FROM "user" WHERE lower(email) IN '
            '(SELECT lower(email) FROM "user" GROUP BY lower(email) HAVING count(*) > 1) '
            "ORDER BY lower(email), created_at"
        )
    )
    ids = [str(row.id) for row in rows]
    if ids:
        raise RuntimeError(
            "These users share an email address apart from its case. Merge or delete the extra accounts, "
            f"then run the migration again: {', '.join(ids)}"
        )


def upgrade() -> None:
    if not context.is_offline_mode():
        _reject_duplicates()
    op.execute('UPDATE "user" SET email = lower(email) WHERE email <> lower(email)')
    for table in ("siteinvitation", "gardeninvitation"):
        op.execute(
            f"UPDATE {table} SET invited_email = lower(invited_email) "  # nosec B608  # noqa: S608  # fixed table names
            "WHERE invited_email <> lower(invited_email)"
        )
    op.create_index("ix_user_email_lower", "user", [sa.text("lower(email)")], unique=True)


def downgrade() -> None:
    # The original case of the emails is not kept, so it cannot be restored.
    op.drop_index("ix_user_email_lower", table_name="user")
