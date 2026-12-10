"""Choose one sandbox backend for the agent: off, pyodide or pyvisor (#0398)."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0022_sandbox_backend"
down_revision: str | None = "0021_desktop_localhost_access"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # An install that had Pyvisor keeps it; every other install starts off.
    from app.config import settings

    default = "pyvisor" if settings.pyvisor_base_url else "off"
    op.add_column(
        "application_settings",
        sa.Column("sandbox_backend", sa.Text(), nullable=False, server_default="off"),
    )
    op.execute(
        sa.text("UPDATE application_settings SET sandbox_backend = :value").bindparams(
            value=default
        )
    )


def downgrade() -> None:
    op.drop_column("application_settings", "sandbox_backend")
