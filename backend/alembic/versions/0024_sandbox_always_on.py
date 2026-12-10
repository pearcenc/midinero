"""The sandbox is always on: a stored ``off`` becomes ``pyodide`` (#0419).

``0023`` moved ``off`` rows once, but Settings could still store ``off`` after
it. The column now holds only ``pyodide`` or ``pyvisor``.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024_sandbox_always_on"
down_revision: str | None = "0023_pyodide_default_sandbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE application_settings SET sandbox_backend = 'pyodide' "
        "WHERE sandbox_backend NOT IN ('pyodide', 'pyvisor')"
    )


def downgrade() -> None:
    # Nothing to restore: which rows were `off` is not recorded.
    pass
