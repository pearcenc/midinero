"""Each data grid's saved column layout, kept with the books (#0437)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_grid_layouts"
down_revision: str | None = "0028_app_wide_settings_file"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "grid_layouts",
        sa.Column("grid_id", sa.Text(), primary_key=True),
        sa.Column("layout", sa.JSON(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("grid_layouts")
