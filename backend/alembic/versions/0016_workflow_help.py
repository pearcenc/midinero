"""Keep contextual workflow-help dismissals across desktop launches (#0349)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016_workflow_help"
down_revision: str | None = "0015_privacy_mask"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "application_settings",
        sa.Column("help_dismissals", sa.JSON(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("application_settings", "help_dismissals")
