"""enforce unique (user_id, key) on memory_entries

Revision ID: 8d2e5f1a9c30
Revises: 7c1d9e4a2b60
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op

revision: str = "8d2e5f1a9c30"
down_revision: Union[str, Sequence[str], None] = "7c1d9e4a2b60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Remove any legacy duplicates keeping the most recently updated row per (user_id, key)
    op.execute(
        """
        DELETE FROM memory_entries a
        USING memory_entries b
        WHERE a.user_id IS NOT NULL
          AND a.user_id = b.user_id
          AND a.key = b.key
          AND a.id < b.id
        """
    )
    op.create_unique_constraint(
        "uq_memory_entries_user_key",
        "memory_entries",
        ["user_id", "key"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_memory_entries_user_key",
        "memory_entries",
        type_="unique",
    )
