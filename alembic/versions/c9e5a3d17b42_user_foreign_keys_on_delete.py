"""add ON DELETE behaviour to foreign keys that point at user, and to careinfo.plant_id

A plant can have more than one careinfo row, and the ORM only deletes one of them with the plant.
garden.user_id is left out on purpose: deleting a user who still owns gardens must fail.

Revision ID: c9e5a3d17b42
Revises: b7c4d9e02f18
Create Date: 2026-12-23 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9e5a3d17b42"
down_revision: str | None = "b7c4d9e02f18"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVITATIONS = ("gardeninvitation", "siteinvitation")
_FOREIGN_KEYS = (
    ("gardenmember", "user_id", "user", "CASCADE"),
    ("passwordresettoken", "user_id", "user", "CASCADE"),
    ("careinfo", "plant_id", "plant", "CASCADE"),
    *((table, "invited_by_user_id", "user", "SET NULL") for table in _INVITATIONS),
)


def _recreate_foreign_key(table: str, column: str, referred_table: str, ondelete: str | None) -> None:
    name = f"{table}_{column}_fkey"  # Postgres's default name, which the earlier migrations relied on
    op.drop_constraint(name, table, type_="foreignkey")
    op.create_foreign_key(name, table, referred_table, [column], ["id"], ondelete=ondelete)


def upgrade() -> None:
    for table in _INVITATIONS:
        op.alter_column(table, "invited_by_user_id", existing_type=sa.Uuid(), nullable=True)
    for table, column, referred_table, ondelete in _FOREIGN_KEYS:
        _recreate_foreign_key(table, column, referred_table, ondelete)


def downgrade() -> None:
    for table, column, referred_table, _ in _FOREIGN_KEYS:
        _recreate_foreign_key(table, column, referred_table, None)
    for table in _INVITATIONS:
        # The old schema can't hold invitations whose inviter was deleted.
        invitations = sa.table(table, sa.column("invited_by_user_id"))
        op.execute(sa.delete(invitations).where(invitations.c.invited_by_user_id.is_(None)))
        op.alter_column(table, "invited_by_user_id", existing_type=sa.Uuid(), nullable=False)
