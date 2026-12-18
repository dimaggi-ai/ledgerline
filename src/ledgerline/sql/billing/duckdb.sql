-- Ledgerline billing reference views (DuckDB). SIMULATED fixtures only. Same ANSI text as sqlite.sql; unverified here (no DuckDB engine installed).
-- Money is stored as integer cents; quantities as REAL in their declared unit.
-- Zero denominators yield NULL via NULLIF, never NaN or an error string.
-- Simplification vs Python: one committed term per (sku, region); the Python model shares
-- one on-demand pool across several terms. Excluded rows (include_flag = 0) never count.

CREATE TABLE IF NOT EXISTS billing_invoice_lines (
    invoice_id TEXT NOT NULL,
    row_index INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    currency TEXT NOT NULL,
    service TEXT NOT NULL,
    region TEXT NOT NULL,
    sku TEXT NOT NULL,
    pricing_model TEXT NOT NULL,
    term TEXT NOT NULL,
    purchased_qty REAL,
    used_qty REAL,
    quantity_unit TEXT,
    gross_cost_cents INTEGER NOT NULL,
    credit_cents INTEGER NOT NULL,
    net_cost_cents INTEGER NOT NULL,
    line_type TEXT NOT NULL,
    adjustment_kind TEXT,
    include_flag INTEGER NOT NULL,
    unsupported_sku INTEGER NOT NULL,
    evidence_class TEXT NOT NULL,
    PRIMARY KEY (invoice_id, row_index)
);

CREATE TABLE IF NOT EXISTS billing_printed_totals (
    invoice_id TEXT NOT NULL PRIMARY KEY,
    printed_total_cents INTEGER
);

CREATE VIEW IF NOT EXISTS v_billing_cash_reconciliation AS
SELECT
    l.invoice_id,
    SUM(CASE WHEN l.line_type = 'charge' THEN l.gross_cost_cents ELSE 0 END) AS gross_charges_cents,
    SUM(CASE WHEN l.line_type = 'charge' THEN l.credit_cents ELSE 0 END) AS inline_credits_cents,
    SUM(CASE WHEN l.line_type = 'adjustment' THEN l.net_cost_cents ELSE 0 END) AS adjustments_cents,
    SUM(l.net_cost_cents) AS net_billed_cents,
    MAX(p.printed_total_cents) AS printed_total_cents,
    MAX(p.printed_total_cents) - SUM(l.net_cost_cents) AS unreconciled_residual_cents,
    SUM(CASE WHEN l.adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge')
             THEN CASE WHEN l.line_type = 'adjustment' THEN l.net_cost_cents ELSE l.credit_cents END
             ELSE 0 END) AS one_off_removed_cents,
    SUM(l.net_cost_cents)
      - SUM(CASE WHEN l.adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge')
                 THEN CASE WHEN l.line_type = 'adjustment' THEN l.net_cost_cents ELSE l.credit_cents END
                 ELSE 0 END) AS recurring_comparison_cents
FROM billing_invoice_lines AS l
LEFT JOIN billing_printed_totals AS p ON p.invoice_id = l.invoice_id
WHERE l.include_flag = 1
GROUP BY l.invoice_id;

CREATE VIEW IF NOT EXISTS v_billing_commitment_metrics AS
WITH accel AS (
    SELECT * FROM billing_invoice_lines
    WHERE include_flag = 1 AND line_type = 'charge' AND unsupported_sku = 0 AND service = 'accelerator'
),
committed AS (
    SELECT invoice_id, sku, region, term,
           SUM(purchased_qty) AS committed_qty,
           SUM(used_qty) AS used_qty,
           SUM(gross_cost_cents) AS committed_cost_cents
    FROM accel WHERE pricing_model = 'committed'
    GROUP BY invoice_id, sku, region, term
),
od AS (
    SELECT invoice_id, sku, region,
           SUM(used_qty) AS od_qty,
           SUM(gross_cost_cents) AS od_cost_cents
    FROM accel WHERE pricing_model IN ('on_demand', 'spot')
    GROUP BY invoice_id, sku, region
),
joined AS (
    SELECT c.*, COALESCE(o.od_qty, 0) AS od_qty, o.od_cost_cents,
           CASE WHEN c.committed_qty - c.used_qty > 0 THEN c.committed_qty - c.used_qty ELSE 0 END AS paid_idle_qty
    FROM committed AS c
    LEFT JOIN od AS o ON o.invoice_id = c.invoice_id AND o.sku = c.sku AND o.region = c.region
)
SELECT
    invoice_id, sku, region, term, committed_qty, used_qty, committed_cost_cents,
    used_qty / NULLIF(committed_qty, 0) AS utilization,
    paid_idle_qty,
    paid_idle_qty * committed_cost_cents / NULLIF(committed_qty, 0) AS paid_idle_value_cents,
    committed_cost_cents / 100.0 / NULLIF(used_qty, 0) AS effective_rate_per_used_unit,
    (committed_cost_cents / NULLIF(committed_qty, 0)) / NULLIF(od_cost_cents / NULLIF(od_qty, 0), 0)
        AS break_even_utilization,
    od_qty,
    CASE WHEN paid_idle_qty < od_qty THEN paid_idle_qty ELSE od_qty END AS overlap_ceiling_qty,
    (CASE WHEN paid_idle_qty < od_qty THEN paid_idle_qty ELSE od_qty END)
        * od_cost_cents / NULLIF(od_qty, 0) AS overlap_ceiling_value_cents
FROM joined;

CREATE VIEW IF NOT EXISTS v_billing_spend_by_service AS
SELECT invoice_id, service,
       SUM(CASE
             WHEN line_type = 'adjustment' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN 0
             WHEN line_type = 'charge' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN gross_cost_cents
             ELSE net_cost_cents END) AS comparison_cents
FROM billing_invoice_lines
WHERE include_flag = 1
GROUP BY invoice_id, service;
