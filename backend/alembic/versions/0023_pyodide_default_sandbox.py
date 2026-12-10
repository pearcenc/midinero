"""Make the local Pyodide sandbox the default backend (#0397).

Rows at ``off`` become ``pyodide``; an install on ``pyvisor`` keeps it. Where no
local host is installed, a turn still runs with the sandbox off, because the
effective backend falls back to ``off`` (app/sandbox.py).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0023_pyodide_default_sandbox"
down_revision: str | None = "0022_sandbox_backend"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        batch_op.alter_column(
            "sandbox_backend",
            existing_type=sa.Text(),
            existing_nullable=False,
            server_default="pyodide",
        )
    op.execute(
        "UPDATE application_settings SET sandbox_backend = 'pyodide' "
        "WHERE sandbox_backend = 'off'"
    )


def downgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        batch_op.alter_column(
            "sandbox_backend",
            existing_type=sa.Text(),
            existing_nullable=False,
            server_default="off",
        )
