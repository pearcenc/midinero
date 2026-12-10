"""Record each QFX import's file hash and date range (#0417).

Lets a preview, and an uploaded statement's chip, warn when the same file or
the same account and dates were imported before. Existing imports have none.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0026_import_fingerprint"
down_revision: str | None = "0025_chat_uploads"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("imports") as batch_op:
        batch_op.add_column(sa.Column("sha256", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("first_date", sa.Date(), nullable=True))
        batch_op.add_column(sa.Column("last_date", sa.Date(), nullable=True))
    op.create_index("ix_imports_sha256", "imports", ["sha256"])


def downgrade() -> None:
    op.drop_index("ix_imports_sha256", table_name="imports")
    with op.batch_alter_table("imports") as batch_op:
        batch_op.drop_column("last_date")
        batch_op.drop_column("first_date")
        batch_op.drop_column("sha256")
