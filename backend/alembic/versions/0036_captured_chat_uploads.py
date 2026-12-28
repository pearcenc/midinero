"""Bind a captured file to one reviewed attachment (#0482)."""

import sqlalchemy as sa

from alembic import op

revision = "0036_captured_chat_uploads"
down_revision = "0035_chat_tool_policies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_uploads", sa.Column("capture_receipt", sa.Text()))
    op.create_index(
        "ix_chat_uploads_capture_receipt",
        "chat_uploads",
        ["capture_receipt"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_chat_uploads_capture_receipt", table_name="chat_uploads")
    op.drop_column("chat_uploads", "capture_receipt")
