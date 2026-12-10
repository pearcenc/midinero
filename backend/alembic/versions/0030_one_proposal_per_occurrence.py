"""At most one proposed link per scheduled occurrence (#0440)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0030_one_proposal_per_occurrence"
down_revision: str | None = "0029_grid_layouts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Keep one proposal per occurrence, the user's latest pick before the
    # matcher's earliest; the others become superseded, as if they had lost it.
    op.execute(
        """
        UPDATE ledger_occurrence_links SET status = 'superseded'
        WHERE status = 'proposed' AND id NOT IN (
            SELECT id FROM (
                SELECT id, ROW_NUMBER() OVER (
                    PARTITION BY occurrence_id
                    ORDER BY source = 'manual' DESC,
                             CASE WHEN source = 'manual' THEN -id ELSE id END
                ) AS rank
                FROM ledger_occurrence_links WHERE status = 'proposed'
            ) WHERE rank = 1
        )
        """
    )
    op.create_index(
        "uq_link_occurrence_proposed",
        "ledger_occurrence_links",
        ["occurrence_id"],
        unique=True,
        sqlite_where=sa.text("status = 'proposed'"),
    )


def downgrade() -> None:
    op.drop_index("uq_link_occurrence_proposed", table_name="ledger_occurrence_links")
