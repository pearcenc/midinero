"""Drop the stored amount mask; it is in-memory UI state now (#0424)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027_mask_in_memory"
down_revision: str | None = "0026_import_fingerprint"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        batch_op.drop_column("mask_amounts")


def downgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        batch_op.add_column(
            sa.Column(
                "mask_amounts", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
