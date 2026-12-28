"""Store approved playbooks, visible revisions and reviewed drafts (#0487)."""

import sqlalchemy as sa

from alembic import op

revision = "0037_playbooks"
down_revision = "0036_captured_chat_uploads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "playbooks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("last_verified_revision", sa.Integer()),
        sa.Column("last_verified_at", sa.DateTime(timezone=True)),
        sa.Column(
            "last_verified_turn_id",
            sa.Integer(),
            sa.ForeignKey("chat_turns.id", ondelete="SET NULL"),
        ),
    )
    op.create_table(
        "playbook_revisions",
        sa.Column(
            "playbook_id",
            sa.Uuid(),
            sa.ForeignKey("playbooks.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column(
            "source_session_id",
            sa.Integer(),
            sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "playbook_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_turn_id",
            sa.Integer(),
            sa.ForeignKey("chat_turns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "playbook_id", sa.Uuid(), sa.ForeignKey("playbooks.id", ondelete="CASCADE")
        ),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("review_token", sa.Text()),
        sa.Column("review_binding", sa.Text()),
        sa.Column(
            "saved_playbook_id",
            sa.Uuid(),
            sa.ForeignKey("playbooks.id", ondelete="SET NULL"),
        ),
        sa.Column("saved_revision", sa.Integer()),
    )
    op.create_index("ix_playbook_drafts_session_id", "playbook_drafts", ["session_id"])
    op.execute(
        "CREATE VIRTUAL TABLE playbooks_fts USING fts5(playbook_id UNINDEXED, title, aliases, scope, procedure, tokenize='porter unicode61')"
    )
    op.execute("""
        CREATE TRIGGER playbooks_remove_search AFTER DELETE ON playbooks BEGIN
            DELETE FROM playbooks_fts WHERE playbook_id = OLD.id;
        END
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER playbooks_remove_search")
    op.execute("DROP TABLE playbooks_fts")
    op.drop_table("playbook_drafts")
    op.drop_table("playbook_revisions")
    op.drop_table("playbooks")
