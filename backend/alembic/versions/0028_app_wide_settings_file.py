"""Move the app-wide settings off the database, into the settings file (#0425).

Only ``local_timezone`` and ``query_financial_data_enabled`` stay on
``application_settings``. ``app.migrate`` copies the rest into a settings file
that does not exist yet, from the launch database only, before this runs; on
any other database they are dropped unread.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0028_app_wide_settings_file"
down_revision: str | None = "0027_mask_in_memory"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> list[sa.Column]:
    """The dropped columns, as the chain had them, for the downgrade."""
    text = sa.Text()
    boolean = sa.Boolean()
    integer = sa.Integer()

    def column(name: str, kind: object, default: object) -> sa.Column:
        return sa.Column(name, kind, nullable=False, server_default=default)

    return [
        column("help_dismissals", sa.JSON(), "{}"),
        column("desktop_token_required", boolean, sa.true()),
        column("desktop_port", integer, "0"),
        column("codex_home_owned", boolean, sa.false()),
        column("active_model_source", text, "codex"),
        column("custom_model_sources", text, "{}"),
        column("sandbox_backend", text, "pyodide"),
        column("chat_model", text, ""),
        column("research_model", text, ""),
        column("purchase_classifier_model", text, ""),
        column("chat_reasoning_effort", text, ""),
        column("research_reasoning_effort", text, ""),
        column("purchase_classifier_reasoning_effort", text, ""),
        # Exact decimals are integer minor units (#0302).
        column("purchase_classifier_input_per_million_usd", integer, "0"),
        column("purchase_classifier_output_per_million_usd", integer, "0"),
        column("web_search_max_uses", integer, "3"),
        column("web_search_live", boolean, sa.false()),
        column("chat_planner_enabled", boolean, sa.true()),
        column("max_plan_steps", integer, "3"),
        column("chat_model_read_timeout_seconds", integer, "120000"),
        column("chat_model_idle_timeout_seconds", integer, "180000"),
        column("chat_turn_timeout_seconds", integer, "1800000"),
        column("chat_sse_heartbeat_seconds", integer, "15000"),
        column("chat_model_retries", integer, "0"),
        sa.Column("env_settings_adopted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        for column in _columns():
            batch_op.drop_column(column.name)


def downgrade() -> None:
    with op.batch_alter_table("application_settings") as batch_op:
        for column in _columns():
            batch_op.add_column(column)
