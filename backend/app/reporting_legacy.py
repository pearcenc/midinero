"""Frozen reporting DDL for revisions 0002–0018 (#0375, #0380, #0387)."""

_VIEWS = (
    """CREATE VIEW agent_reporting_accounts AS
SELECT a.id AS account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           a.institution_name,
           a.opening_balance AS opening_balance_cents,
           a.opening_balance + COALESCE(
               (SELECT sum(e.amount) FROM ledger_entries e
                WHERE e.account_id = a.id), 0
           ) AS current_balance_cents,
           a.statement_close_day,
           a.payment_due_day,
           a.statement_balance AS statement_balance_cents,
           a.statement_balance_asof,
           a.credit_limit AS credit_limit_cents,
           a.interest_rate AS interest_rate_micros,
           -- Derivations, twinned with app/heloc.py and reconciled by a test.
           -- NULL on every non-HELOC kind. Exact: minor units are integers, so
           -- max(0, -balance) needs no rounding at all.
           CASE WHEN a.kind = 'heloc' THEN
               max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS amount_owed_cents,
           CASE WHEN a.kind = 'heloc' AND a.credit_limit IS NOT NULL THEN
               a.credit_limit - max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS available_credit_cents,
           CASE WHEN a.kind = 'heloc'
                     AND a.credit_limit IS NOT NULL
                     AND a.credit_limit <> 0 THEN
               -- Three decimal places, carried as integer thousandths so the
               -- percentage is exact too.
               (max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0))) * 100000
                + a.credit_limit / 2) / a.credit_limit
           END AS utilization_millipercent
    FROM accounts a
""",
    """CREATE VIEW agent_reporting_heloc_snapshots AS
SELECT s.id AS heloc_snapshot_id,
           s.account_id,
           a.name AS account_name,
           s.as_of,
           s.amount_due AS amount_due_cents,
           s.next_due_date,
           s.payoff_amount AS payoff_amount_cents,
           s.payoff_through_date,
           s.interest_ytd AS interest_ytd_cents,
           s.interest_prior_year AS interest_prior_year_cents,
           s.late_fees AS late_fees_cents,
           (s.id = first_value(s.id) OVER (
               PARTITION BY s.account_id ORDER BY s.as_of DESC, s.id DESC
           )) AS is_latest
    FROM heloc_snapshots s
    JOIN accounts a ON a.id = s.account_id
""",
    """CREATE VIEW agent_reporting_tags AS
SELECT t.id AS tag_id, t.name AS tag_name, t.color,
           (SELECT count(*) FROM ledger_entry_tags let WHERE let.tag_id = t.id)
               AS ledger_entry_count,
           (SELECT count(*) FROM recurring_item_tags rit WHERE rit.tag_id = t.id)
               AS recurring_item_count
    FROM tags t
""",
    """CREATE VIEW agent_reporting_ledger_entry_tags AS
SELECT let.ledger_entry_id, t.id AS tag_id, t.name AS tag_name
    FROM ledger_entry_tags let
    JOIN tags t ON t.id = let.tag_id
""",
    """CREATE VIEW agent_reporting_recurring_item_tags AS
SELECT rit.item_id AS recurring_item_id, t.id AS tag_id, t.name AS tag_name
    FROM recurring_item_tags rit
    JOIN tags t ON t.id = rit.tag_id
""",
    """CREATE VIEW agent_reporting_ledger_entries AS
SELECT e.id AS ledger_entry_id,
           e.budget_category_id,
           e.account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           a.opening_balance + sum(e.amount) OVER (
               PARTITION BY e.account_id ORDER BY e.date, e.id
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
           ) AS running_balance_cents,
           tr.id AS transfer_id,
           CASE WHEN tr.from_entry_id = e.id THEN 'from'
                WHEN tr.to_entry_id = e.id THEN 'to' END AS transfer_direction,
           (SELECT json_group_array(t.name)
            FROM (SELECT t2.name
                  FROM ledger_entry_tags let
                  JOIN tags t2 ON t2.id = let.tag_id
                  WHERE let.ledger_entry_id = e.id
                  ORDER BY t2.name) t) AS tag_names
    FROM ledger_entries e
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_payees AS
SELECT p.id AS payee_id,
           p.name AS payee,
           (SELECT count(*) FROM recurring_items r WHERE r.payee_id = p.id)
               AS recurring_item_count
    FROM payees p
""",
    """CREATE VIEW agent_reporting_recurring_items AS
SELECT r.id AS recurring_item_id,
           r.budget_category_id,
           r.kind AS recurring_kind,
           r.payee_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS signed_amount_cents,
           r.frequency,
           CASE r.frequency
             WHEN 'once' THEN 'Only once'
             WHEN 'daily' THEN 'Daily'
             WHEN 'weekly' THEN 'Weekly'
             WHEN 'biweekly' THEN 'Every other week'
             WHEN 'semimonthly' THEN 'Twice a month'
             WHEN 'monthly' THEN 'Monthly'
             WHEN 'bimonthly' THEN 'Every other month'
             WHEN 'quarterly' THEN 'Every three months'
             WHEN 'every4months' THEN 'Every 4 months'
             WHEN 'semiannual' THEN 'Twice a year'
             WHEN 'every6months' THEN 'Every 6 months'
             WHEN 'yearly' THEN 'Yearly'
           END AS frequency_label,
           r.next_date,
           r.remaining_count,
           r.memo,
           r.active,
           pending.due_date,
           pending.status AS occurrence_status,
           -- A pending occurrence records no amount; it is due at its
           -- override, else the series amount (#0318).
           CASE WHEN pending.id IS NOT NULL THEN COALESCE(
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = r.id AND ov.due_date = pending.due_date),
               r.amount
           ) END AS scheduled_amount_cents,
           CASE WHEN pending.due_date < local_today()
                THEN julianday(local_today()) - julianday(pending.due_date)
                ELSE 0 END AS overdue_days,
           (SELECT max(e.date)
            FROM recurring_occurrences o
            JOIN ledger_entries e ON e.id = o.ledger_entry_id
            WHERE o.item_id = r.id AND o.status = 'entered') AS last_posted,
           CASE WHEN pending.due_date >= local_today() THEN 'active'
                ELSE 'never used' END AS liveness,
           (SELECT json_group_array(t.name)
            FROM (SELECT t2.name
                  FROM recurring_item_tags rit
                  JOIN tags t2 ON t2.id = rit.tag_id
                  WHERE rit.item_id = r.id
                  ORDER BY t2.name) t) AS tag_names,
           -- Whether the pending occurrence has its own amount (#0322).
           EXISTS (SELECT 1 FROM recurring_occurrence_overrides ov
                   WHERE ov.item_id = r.id AND ov.due_date = pending.due_date)
               AS next_amount_overridden
    FROM recurring_items r
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
    LEFT JOIN recurring_occurrences pending
      ON pending.id = (
          SELECT o.id FROM recurring_occurrences o
          WHERE o.item_id = r.id AND o.status = 'pending'
          ORDER BY o.seq LIMIT 1
      )
""",
    """CREATE VIEW agent_reporting_recurring_occurrences AS
SELECT o.id AS occurrence_id,
           o.item_id AS recurring_item_id,
           o.seq,
           o.due_date,
           -- Recorded once resolved; while pending, the override else the
           -- series amount (#0318).
           (CASE WHEN r.kind = 'bill' THEN -1 ELSE 1 END) * COALESCE(
               o.scheduled_amount,
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = o.item_id AND ov.due_date = o.due_date),
               r.amount
           ) AS signed_amount_cents,
           o.status AS occurrence_status,
           o.ledger_entry_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrences o
    JOIN recurring_items r ON r.id = o.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_recurring_amount_overrides AS
SELECT ov.item_id AS recurring_item_id,
           r.kind AS recurring_kind,
           ov.due_date,
           CASE WHEN r.kind = 'bill' THEN -ov.amount ELSE ov.amount END
               AS signed_amount_cents,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS series_signed_amount_cents,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrence_overrides ov
    JOIN recurring_items r ON r.id = ov.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_import_batches AS
SELECT b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           count(DISTINCT i.account_id) AS account_count,
           sum(i.inserted_count) AS inserted_entry_count,
           sum(i.skipped_count) AS skipped_entry_count
    FROM import_batches b
    JOIN imports i ON i.batch_id = b.id
    GROUP BY b.id
""",
    """CREATE VIEW agent_reporting_latest_import_entries AS
SELECT e.id AS ledger_entry_id,
           b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           e.account_id,
           a.name AS account_name,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           payee_key(e.payee) AS payee_key,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           (tr.id IS NOT NULL OR e.kind = 'transfer') AS is_transfer,
           (e.amount >= 0) AS is_deposit,
           (SELECT json_group_array(t.id)
            FROM (SELECT t2.id
                  FROM ledger_entry_tags let
                  JOIN tags t2 ON t2.id = let.tag_id
                  WHERE let.ledger_entry_id = e.id
                  ORDER BY t2.id) t) AS tag_ids,
           (SELECT json_group_array(t.name)
            FROM (SELECT t2.id, t2.name
                  FROM ledger_entry_tags let
                  JOIN tags t2 ON t2.id = let.tag_id
                  WHERE let.ledger_entry_id = e.id
                  ORDER BY t2.id) t) AS tag_names,
           (SELECT count(*) FROM ledger_entry_tags let
            WHERE let.ledger_entry_id = e.id) AS tag_count
    FROM (
        SELECT b2.id
        FROM import_batches b2
        JOIN imports i2 ON i2.batch_id = b2.id
        GROUP BY b2.id, b2.completed_at
        HAVING sum(i2.inserted_count) > 0
        ORDER BY b2.completed_at DESC, b2.id DESC
        LIMIT 1
    ) latest
    JOIN import_batches b ON b.id = latest.id
    JOIN imports i ON i.batch_id = b.id
    JOIN ledger_entries e ON e.import_id = i.id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_latest_import_tag_evidence AS
SELECT t.payee_key, t.payee, t.entry_ids, t.entry_count,
           t.total_amount_cents,
           COALESCE(e.historical_entry_count, 0) AS historical_entry_count,
           CASE WHEN e.historical_entry_count IS NULL THEN 'unseen'
                WHEN e.distinct_tag_set_count = 1 THEN 'consistent'
                ELSE 'conflicting' END AS evidence_status,
           CASE WHEN e.distinct_tag_set_count = 1
                THEN (SELECT h.tag_ids FROM (
        SELECT t.payee_key,
               e.id AS ledger_entry_id,
               (SELECT json_group_array(x.tag_id)
                FROM (SELECT let2.tag_id FROM ledger_entry_tags let2
                      WHERE let2.ledger_entry_id = e.id
                      ORDER BY let2.tag_id) x) AS tag_ids
        FROM (
        SELECT payee_key,
               min(payee) AS payee,
               json_group_array(ledger_entry_id) AS entry_ids,
               count(*) AS entry_count,
               sum(amount_cents) AS total_amount_cents
        FROM agent_reporting_latest_import_entries
        WHERE NOT is_transfer AND NOT is_deposit AND tag_count = 0
        GROUP BY payee_key
) t
        JOIN ledger_entries e ON payee_key(e.payee) = t.payee_key
        JOIN ledger_entry_tags let ON let.ledger_entry_id = e.id
        WHERE NOT EXISTS (
            SELECT 1 FROM agent_reporting_latest_import_entries lie
            WHERE lie.ledger_entry_id = e.id
        )
        GROUP BY t.payee_key, e.id
) h
                      WHERE h.payee_key = t.payee_key
                      ORDER BY h.ledger_entry_id LIMIT 1)
                ELSE json_array() END AS consistent_tag_ids
    FROM (
        SELECT payee_key,
               min(payee) AS payee,
               json_group_array(ledger_entry_id) AS entry_ids,
               count(*) AS entry_count,
               sum(amount_cents) AS total_amount_cents
        FROM agent_reporting_latest_import_entries
        WHERE NOT is_transfer AND NOT is_deposit AND tag_count = 0
        GROUP BY payee_key
) t
    LEFT JOIN (
        SELECT payee_key,
               count(*) AS historical_entry_count,
               count(DISTINCT tag_ids) AS distinct_tag_set_count
        FROM (
        SELECT t.payee_key,
               e.id AS ledger_entry_id,
               (SELECT json_group_array(x.tag_id)
                FROM (SELECT let2.tag_id FROM ledger_entry_tags let2
                      WHERE let2.ledger_entry_id = e.id
                      ORDER BY let2.tag_id) x) AS tag_ids
        FROM (
        SELECT payee_key,
               min(payee) AS payee,
               json_group_array(ledger_entry_id) AS entry_ids,
               count(*) AS entry_count,
               sum(amount_cents) AS total_amount_cents
        FROM agent_reporting_latest_import_entries
        WHERE NOT is_transfer AND NOT is_deposit AND tag_count = 0
        GROUP BY payee_key
) t
        JOIN ledger_entries e ON payee_key(e.payee) = t.payee_key
        JOIN ledger_entry_tags let ON let.ledger_entry_id = e.id
        WHERE NOT EXISTS (
            SELECT 1 FROM agent_reporting_latest_import_entries lie
            WHERE lie.ledger_entry_id = e.id
        )
        GROUP BY t.payee_key, e.id
) history GROUP BY payee_key
) e ON e.payee_key = t.payee_key
""",
)

_DROP = (
    "DROP VIEW IF EXISTS agent_reporting_latest_import_tag_evidence",
    "DROP VIEW IF EXISTS agent_reporting_latest_import_entries",
    "DROP VIEW IF EXISTS agent_reporting_import_batches",
    "DROP VIEW IF EXISTS agent_reporting_recurring_amount_overrides",
    "DROP VIEW IF EXISTS agent_reporting_recurring_occurrences",
    "DROP VIEW IF EXISTS agent_reporting_recurring_items",
    "DROP VIEW IF EXISTS agent_reporting_payees",
    "DROP VIEW IF EXISTS agent_reporting_ledger_entries",
    "DROP VIEW IF EXISTS agent_reporting_recurring_item_tags",
    "DROP VIEW IF EXISTS agent_reporting_ledger_entry_tags",
    "DROP VIEW IF EXISTS agent_reporting_tags",
    "DROP VIEW IF EXISTS agent_reporting_heloc_snapshots",
    "DROP VIEW IF EXISTS agent_reporting_accounts",
)


def create_views_sql(*, include_budget_categories: bool = True) -> tuple[str, ...]:
    if include_budget_categories:
        return _VIEWS
    return tuple(
        sql.replace("           e.budget_category_id,\n", "").replace(
            "           r.budget_category_id,\n", ""
        )
        for sql in _VIEWS
    )


def drop_views_sql() -> tuple[str, ...]:
    return _DROP


# Frozen single-label views before Budget Only storage (#0380).
_LABEL_VIEWS = (
    """CREATE VIEW agent_reporting_accounts AS
SELECT a.id AS account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           a.institution_name,
           a.opening_balance AS opening_balance_cents,
           a.opening_balance + COALESCE(
               (SELECT sum(e.amount) FROM ledger_entries e
                WHERE e.account_id = a.id), 0
           ) AS current_balance_cents,
           a.statement_close_day,
           a.payment_due_day,
           a.statement_balance AS statement_balance_cents,
           a.statement_balance_asof,
           a.credit_limit AS credit_limit_cents,
           a.interest_rate AS interest_rate_micros,
           -- Derivations, twinned with app/heloc.py and reconciled by a test.
           -- NULL on every non-HELOC kind. Exact: minor units are integers, so
           -- max(0, -balance) needs no rounding at all.
           CASE WHEN a.kind = 'heloc' THEN
               max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS amount_owed_cents,
           CASE WHEN a.kind = 'heloc' AND a.credit_limit IS NOT NULL THEN
               a.credit_limit - max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS available_credit_cents,
           CASE WHEN a.kind = 'heloc'
                     AND a.credit_limit IS NOT NULL
                     AND a.credit_limit <> 0 THEN
               -- Three decimal places, carried as integer thousandths so the
               -- percentage is exact too.
               (max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0))) * 100000
                + a.credit_limit / 2) / a.credit_limit
           END AS utilization_millipercent
    FROM accounts a
""",
    """CREATE VIEW agent_reporting_heloc_snapshots AS
SELECT s.id AS heloc_snapshot_id,
           s.account_id,
           a.name AS account_name,
           s.as_of,
           s.amount_due AS amount_due_cents,
           s.next_due_date,
           s.payoff_amount AS payoff_amount_cents,
           s.payoff_through_date,
           s.interest_ytd AS interest_ytd_cents,
           s.interest_prior_year AS interest_prior_year_cents,
           s.late_fees AS late_fees_cents,
           (s.id = first_value(s.id) OVER (
               PARTITION BY s.account_id ORDER BY s.as_of DESC, s.id DESC
           )) AS is_latest
    FROM heloc_snapshots s
    JOIN accounts a ON a.id = s.account_id
""",
    """CREATE VIEW agent_reporting_labels AS
SELECT l.id AS label_id, l.name AS label_name, l.color,
           (SELECT count(*) FROM ledger_entries e WHERE e.label_id = l.id)
               AS ledger_entry_count,
           (SELECT count(*) FROM recurring_items r WHERE r.label_id = l.id)
               AS recurring_item_count
    FROM labels l
""",
    """CREATE VIEW agent_reporting_ledger_entries AS
SELECT e.id AS ledger_entry_id,
           e.label_id,
           lb.name AS label_name,
           e.account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           a.opening_balance + sum(e.amount) OVER (
               PARTITION BY e.account_id ORDER BY e.date, e.id
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
           ) AS running_balance_cents,
           tr.id AS transfer_id,
           CASE WHEN tr.from_entry_id = e.id THEN 'from'
                WHEN tr.to_entry_id = e.id THEN 'to' END AS transfer_direction
    FROM ledger_entries e
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_payees AS
SELECT p.id AS payee_id,
           p.name AS payee,
           (SELECT count(*) FROM recurring_items r WHERE r.payee_id = p.id)
               AS recurring_item_count
    FROM payees p
""",
    """CREATE VIEW agent_reporting_recurring_items AS
SELECT r.id AS recurring_item_id,
           r.label_id,
           lb.name AS label_name,
           r.kind AS recurring_kind,
           r.payee_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS signed_amount_cents,
           r.frequency,
           CASE r.frequency
             WHEN 'once' THEN 'Only once'
             WHEN 'daily' THEN 'Daily'
             WHEN 'weekly' THEN 'Weekly'
             WHEN 'biweekly' THEN 'Every other week'
             WHEN 'semimonthly' THEN 'Twice a month'
             WHEN 'monthly' THEN 'Monthly'
             WHEN 'bimonthly' THEN 'Every other month'
             WHEN 'quarterly' THEN 'Every three months'
             WHEN 'every4months' THEN 'Every 4 months'
             WHEN 'semiannual' THEN 'Twice a year'
             WHEN 'every6months' THEN 'Every 6 months'
             WHEN 'yearly' THEN 'Yearly'
           END AS frequency_label,
           r.next_date,
           r.remaining_count,
           r.memo,
           r.active,
           pending.due_date,
           pending.status AS occurrence_status,
           -- A pending occurrence records no amount; it is due at its
           -- override, else the series amount (#0318).
           CASE WHEN pending.id IS NOT NULL THEN COALESCE(
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = r.id AND ov.due_date = pending.due_date),
               r.amount
           ) END AS scheduled_amount_cents,
           CASE WHEN pending.due_date < local_today()
                THEN julianday(local_today()) - julianday(pending.due_date)
                ELSE 0 END AS overdue_days,
           (SELECT max(e.date)
            FROM recurring_occurrences o
            JOIN ledger_entries e ON e.id = o.ledger_entry_id
            WHERE o.item_id = r.id AND o.status = 'entered') AS last_posted,
           CASE WHEN pending.due_date >= local_today() THEN 'active'
                ELSE 'never used' END AS liveness,
           -- Whether the pending occurrence has its own amount (#0322).
           EXISTS (SELECT 1 FROM recurring_occurrence_overrides ov
                   WHERE ov.item_id = r.id AND ov.due_date = pending.due_date)
               AS next_amount_overridden
    FROM recurring_items r
    LEFT JOIN labels lb ON lb.id = r.label_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
    LEFT JOIN recurring_occurrences pending
      ON pending.id = (
          SELECT o.id FROM recurring_occurrences o
          WHERE o.item_id = r.id AND o.status = 'pending'
          ORDER BY o.seq LIMIT 1
      )
""",
    """CREATE VIEW agent_reporting_recurring_occurrences AS
SELECT o.id AS occurrence_id,
           o.item_id AS recurring_item_id,
           o.seq,
           o.due_date,
           -- Recorded once resolved; while pending, the override else the
           -- series amount (#0318).
           (CASE WHEN r.kind = 'bill' THEN -1 ELSE 1 END) * COALESCE(
               o.scheduled_amount,
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = o.item_id AND ov.due_date = o.due_date),
               r.amount
           ) AS signed_amount_cents,
           o.status AS occurrence_status,
           o.ledger_entry_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrences o
    JOIN recurring_items r ON r.id = o.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_recurring_amount_overrides AS
SELECT ov.item_id AS recurring_item_id,
           r.kind AS recurring_kind,
           ov.due_date,
           CASE WHEN r.kind = 'bill' THEN -ov.amount ELSE ov.amount END
               AS signed_amount_cents,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS series_signed_amount_cents,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrence_overrides ov
    JOIN recurring_items r ON r.id = ov.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_import_batches AS
SELECT b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           count(DISTINCT i.account_id) AS account_count,
           sum(i.inserted_count) AS inserted_entry_count,
           sum(i.skipped_count) AS skipped_entry_count
    FROM import_batches b
    JOIN imports i ON i.batch_id = b.id
    GROUP BY b.id
""",
    """CREATE VIEW agent_reporting_latest_import_entries AS
SELECT e.id AS ledger_entry_id,
           b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           e.account_id,
           a.name AS account_name,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           payee_key(e.payee) AS payee_key,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           (tr.id IS NOT NULL OR e.kind = 'transfer') AS is_transfer,
           (e.amount >= 0) AS is_deposit,
           e.label_id,
           lb.name AS label_name
    FROM (
        SELECT b2.id
        FROM import_batches b2
        JOIN imports i2 ON i2.batch_id = b2.id
        GROUP BY b2.id, b2.completed_at
        HAVING sum(i2.inserted_count) > 0
        ORDER BY b2.completed_at DESC, b2.id DESC
        LIMIT 1
    ) latest
    JOIN import_batches b ON b.id = latest.id
    JOIN imports i ON i.batch_id = b.id
    JOIN ledger_entries e ON e.import_id = i.id
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_latest_import_label_evidence AS
SELECT t.payee_key, t.payee, t.entry_ids, t.entry_count, t.total_amount_cents,
           COALESCE(h.historical_entry_count, 0) AS historical_entry_count,
           COALESCE(h.distinct_label_count, 0) AS distinct_label_count,
           CASE WHEN h.historical_entry_count IS NULL THEN 'unseen'
                WHEN h.distinct_label_count = 1 THEN 'consistent'
                ELSE 'conflicting' END AS evidence_status,
           CASE WHEN h.distinct_label_count = 1 THEN h.label_id END
               AS consistent_label_id,
           CASE WHEN h.distinct_label_count = 1 THEN lb.name END
               AS consistent_label_name
    FROM (
    SELECT payee_key, min(payee) AS payee,
           json_group_array(ledger_entry_id) AS entry_ids,
           count(*) AS entry_count, sum(amount_cents) AS total_amount_cents
    FROM agent_reporting_latest_import_entries
    WHERE NOT is_transfer AND NOT is_deposit AND label_id IS NULL
    GROUP BY payee_key
) t
    LEFT JOIN (
        SELECT payee_key, count(*) AS historical_entry_count,
               count(DISTINCT label_id) AS distinct_label_count,
               min(label_id) AS label_id
        FROM (
    SELECT t.payee_key, e.id AS ledger_entry_id, e.label_id
    FROM (
    SELECT payee_key, min(payee) AS payee,
           json_group_array(ledger_entry_id) AS entry_ids,
           count(*) AS entry_count, sum(amount_cents) AS total_amount_cents
    FROM agent_reporting_latest_import_entries
    WHERE NOT is_transfer AND NOT is_deposit AND label_id IS NULL
    GROUP BY payee_key
) t
    JOIN ledger_entries e ON payee_key(e.payee) = t.payee_key
    WHERE e.label_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM agent_reporting_latest_import_entries lie
        WHERE lie.ledger_entry_id = e.id
    )
) history GROUP BY payee_key
    ) h ON h.payee_key = t.payee_key
    LEFT JOIN labels lb ON lb.id = h.label_id
""",
)


def create_label_views_sql() -> tuple[str, ...]:
    return _LABEL_VIEWS


_ALLOWANCE_VIEWS = (
    """CREATE VIEW agent_reporting_accounts AS
SELECT a.id AS account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           a.institution_name,
           a.opening_balance AS opening_balance_cents,
           a.opening_balance + COALESCE(
               (SELECT sum(e.amount) FROM ledger_entries e
                WHERE e.account_id = a.id), 0
           ) AS current_balance_cents,
           a.statement_close_day,
           a.payment_due_day,
           a.statement_balance AS statement_balance_cents,
           a.statement_balance_asof,
           a.credit_limit AS credit_limit_cents,
           a.interest_rate AS interest_rate_micros,
           -- Derivations, twinned with app/heloc.py and reconciled by a test.
           -- NULL on every non-HELOC kind. Exact: minor units are integers, so
           -- max(0, -balance) needs no rounding at all.
           CASE WHEN a.kind = 'heloc' THEN
               max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS amount_owed_cents,
           CASE WHEN a.kind = 'heloc' AND a.credit_limit IS NOT NULL THEN
               a.credit_limit - max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0)))
           END AS available_credit_cents,
           CASE WHEN a.kind = 'heloc'
                     AND a.credit_limit IS NOT NULL
                     AND a.credit_limit <> 0 THEN
               -- Three decimal places, carried as integer thousandths so the
               -- percentage is exact too.
               (max(0, -(a.opening_balance + COALESCE(
                   (SELECT sum(e.amount) FROM ledger_entries e
                    WHERE e.account_id = a.id), 0))) * 100000
                + a.credit_limit / 2) / a.credit_limit
           END AS utilization_millipercent
    FROM accounts a
""",
    """CREATE VIEW agent_reporting_heloc_snapshots AS
SELECT s.id AS heloc_snapshot_id,
           s.account_id,
           a.name AS account_name,
           s.as_of,
           s.amount_due AS amount_due_cents,
           s.next_due_date,
           s.payoff_amount AS payoff_amount_cents,
           s.payoff_through_date,
           s.interest_ytd AS interest_ytd_cents,
           s.interest_prior_year AS interest_prior_year_cents,
           s.late_fees AS late_fees_cents,
           (s.id = first_value(s.id) OVER (
               PARTITION BY s.account_id ORDER BY s.as_of DESC, s.id DESC
           )) AS is_latest
    FROM heloc_snapshots s
    JOIN accounts a ON a.id = s.account_id
""",
    """CREATE VIEW agent_reporting_labels AS
SELECT l.id AS label_id, l.name AS label_name, l.color,
           (SELECT count(*) FROM ledger_entries e WHERE e.label_id = l.id)
               AS ledger_entry_count,
           (SELECT count(*) FROM recurring_items r WHERE r.label_id = l.id)
               AS recurring_item_count
    FROM labels l
""",
    """CREATE VIEW agent_reporting_ledger_entries AS
SELECT e.id AS ledger_entry_id,
           e.label_id,
           lb.name AS label_name,
           e.account_id,
           a.name AS account_name,
           a.kind AS account_kind,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           a.opening_balance + sum(e.amount) OVER (
               PARTITION BY e.account_id ORDER BY e.date, e.id
               ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
           ) AS running_balance_cents,
           tr.id AS transfer_id,
           CASE WHEN tr.from_entry_id = e.id THEN 'from'
                WHEN tr.to_entry_id = e.id THEN 'to' END AS transfer_direction
    FROM ledger_entries e
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_payees AS
SELECT p.id AS payee_id,
           p.name AS payee,
           (SELECT count(*) FROM recurring_items r WHERE r.payee_id = p.id)
               AS recurring_item_count
    FROM payees p
""",
    """CREATE VIEW agent_reporting_recurring_items AS
SELECT r.id AS recurring_item_id,
           r.label_id,
           lb.name AS label_name,
           r.kind AS recurring_kind,
           r.budget_only,
           r.payee_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS signed_amount_cents,
           r.frequency,
           CASE r.frequency
             WHEN 'once' THEN 'Only once'
             WHEN 'daily' THEN 'Daily'
             WHEN 'weekly' THEN 'Weekly'
             WHEN 'biweekly' THEN 'Every other week'
             WHEN 'semimonthly' THEN 'Twice a month'
             WHEN 'monthly' THEN 'Monthly'
             WHEN 'bimonthly' THEN 'Every other month'
             WHEN 'quarterly' THEN 'Every three months'
             WHEN 'every4months' THEN 'Every 4 months'
             WHEN 'semiannual' THEN 'Twice a year'
             WHEN 'every6months' THEN 'Every 6 months'
             WHEN 'yearly' THEN 'Yearly'
           END AS frequency_label,
           COALESCE(effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day), r.next_date) AS next_date,
           effective_remaining(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) AS remaining_count,
           r.memo,
           r.active,
           effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) AS due_date,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) IS NOT NULL THEN pending.status END AS occurrence_status,
           -- A pending occurrence records no amount; it is due at its
           -- override, else the series amount (#0318).
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) IS NOT NULL THEN COALESCE(
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = r.id AND ov.due_date = effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day)),
               r.amount
           ) END AS scheduled_amount_cents,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) < local_today()
                THEN julianday(local_today()) - julianday(effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day))
                ELSE 0 END AS overdue_days,
           (SELECT max(e.date)
            FROM recurring_occurrences o
            JOIN ledger_entries e ON e.id = o.ledger_entry_id
            WHERE o.item_id = r.id AND o.status = 'entered') AS last_posted,
           CASE WHEN effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day) >= local_today() THEN 'active'
                ELSE 'never used' END AS liveness,
           -- Whether the pending occurrence has its own amount (#0322).
           EXISTS (SELECT 1 FROM recurring_occurrence_overrides ov
                   WHERE ov.item_id = r.id AND ov.due_date = effective_due(r.budget_only, r.active, pending.due_date, r.frequency, r.remaining_count, r.anchor_day))
               AS next_amount_overridden
    FROM recurring_items r
    LEFT JOIN labels lb ON lb.id = r.label_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
    LEFT JOIN recurring_occurrences pending
      ON pending.id = (
          SELECT o.id FROM recurring_occurrences o
          WHERE o.item_id = r.id AND o.status = 'pending'
          ORDER BY o.seq LIMIT 1
      )
""",
    """CREATE VIEW agent_reporting_recurring_occurrences AS
SELECT o.id AS occurrence_id,
           o.item_id AS recurring_item_id,
           o.seq,
           o.due_date,
           -- Recorded once resolved; while pending, the override else the
           -- series amount (#0318).
           (CASE WHEN r.kind = 'bill' THEN -1 ELSE 1 END) * COALESCE(
               o.scheduled_amount,
               (SELECT ov.amount FROM recurring_occurrence_overrides ov
                WHERE ov.item_id = o.item_id AND ov.due_date = o.due_date),
               r.amount
           ) AS signed_amount_cents,
           CASE WHEN r.budget_only AND r.active AND o.status = 'pending'
                     AND o.due_date < local_today() THEN 'dismissed'
                ELSE o.status END AS occurrence_status,
           o.ledger_entry_id,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrences o
    JOIN recurring_items r ON r.id = o.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_recurring_amount_overrides AS
SELECT ov.item_id AS recurring_item_id,
           r.kind AS recurring_kind,
           ov.due_date,
           CASE WHEN r.kind = 'bill' THEN -ov.amount ELSE ov.amount END
               AS signed_amount_cents,
           CASE WHEN r.kind = 'bill' THEN -r.amount ELSE r.amount END
               AS series_signed_amount_cents,
           r.account_id,
           a.name AS account_name,
           p.name AS payee
    FROM recurring_occurrence_overrides ov
    JOIN recurring_items r ON r.id = ov.item_id
    JOIN accounts a ON a.id = r.account_id
    JOIN payees p ON p.id = r.payee_id
""",
    """CREATE VIEW agent_reporting_import_batches AS
SELECT b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           count(DISTINCT i.account_id) AS account_count,
           sum(i.inserted_count) AS inserted_entry_count,
           sum(i.skipped_count) AS skipped_entry_count
    FROM import_batches b
    JOIN imports i ON i.batch_id = b.id
    GROUP BY b.id
""",
    """CREATE VIEW agent_reporting_latest_import_entries AS
SELECT e.id AS ledger_entry_id,
           b.id AS import_batch_id,
           b.source AS import_source,
           b.completed_at,
           e.account_id,
           a.name AS account_name,
           e.date,
           e.amount AS amount_cents,
           e.payee,
           payee_key(e.payee) AS payee_key,
           e.memo,
           e.kind AS entry_kind,
           e.source AS entry_source,
           (tr.id IS NOT NULL OR e.kind = 'transfer') AS is_transfer,
           (e.amount >= 0) AS is_deposit,
           e.label_id,
           lb.name AS label_name
    FROM (
        SELECT b2.id
        FROM import_batches b2
        JOIN imports i2 ON i2.batch_id = b2.id
        GROUP BY b2.id, b2.completed_at
        HAVING sum(i2.inserted_count) > 0
        ORDER BY b2.completed_at DESC, b2.id DESC
        LIMIT 1
    ) latest
    JOIN import_batches b ON b.id = latest.id
    JOIN imports i ON i.batch_id = b.id
    JOIN ledger_entries e ON e.import_id = i.id
    LEFT JOIN labels lb ON lb.id = e.label_id
    JOIN accounts a ON a.id = e.account_id
    LEFT JOIN transfers tr
      ON tr.from_entry_id = e.id OR tr.to_entry_id = e.id
""",
    """CREATE VIEW agent_reporting_latest_import_label_evidence AS
SELECT t.payee_key, t.payee, t.entry_ids, t.entry_count, t.total_amount_cents,
           COALESCE(h.historical_entry_count, 0) AS historical_entry_count,
           COALESCE(h.distinct_label_count, 0) AS distinct_label_count,
           CASE WHEN h.historical_entry_count IS NULL THEN 'unseen'
                WHEN h.distinct_label_count = 1 THEN 'consistent'
                ELSE 'conflicting' END AS evidence_status,
           CASE WHEN h.distinct_label_count = 1 THEN h.label_id END
               AS consistent_label_id,
           CASE WHEN h.distinct_label_count = 1 THEN lb.name END
               AS consistent_label_name
    FROM (
    SELECT payee_key, min(payee) AS payee,
           json_group_array(ledger_entry_id) AS entry_ids,
           count(*) AS entry_count, sum(amount_cents) AS total_amount_cents
    FROM agent_reporting_latest_import_entries
    WHERE NOT is_transfer AND NOT is_deposit AND label_id IS NULL
    GROUP BY payee_key
) t
    LEFT JOIN (
        SELECT payee_key, count(*) AS historical_entry_count,
               count(DISTINCT label_id) AS distinct_label_count,
               min(label_id) AS label_id
        FROM (
    SELECT t.payee_key, e.id AS ledger_entry_id, e.label_id
    FROM (
    SELECT payee_key, min(payee) AS payee,
           json_group_array(ledger_entry_id) AS entry_ids,
           count(*) AS entry_count, sum(amount_cents) AS total_amount_cents
    FROM agent_reporting_latest_import_entries
    WHERE NOT is_transfer AND NOT is_deposit AND label_id IS NULL
    GROUP BY payee_key
) t
    JOIN ledger_entries e ON payee_key(e.payee) = t.payee_key
    WHERE e.label_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM agent_reporting_latest_import_entries lie
        WHERE lie.ledger_entry_id = e.id
    )
) history GROUP BY payee_key
    ) h ON h.payee_key = t.payee_key
    LEFT JOIN labels lb ON lb.id = h.label_id
""",
)


def create_allowance_views_sql() -> tuple[str, ...]:
    return _ALLOWANCE_VIEWS
