-- Ledgerline billing reference views (BigQuery). SIMULATED fixtures only. Replace ${dataset}. Unverified here (no BigQuery access).
-- Money is stored as integer cents; quantities as FLOAT64 in their declared unit.
-- Zero denominators yield NULL via NULLIF, never NaN or an error string.
-- Simplification vs Python: one committed term per (sku, region); the Python model shares
-- one on-demand pool across several terms. Excluded rows (include_flag = 0) never count.
-- No reliability reserve is applied here. Line amounts load as cents, so derived sub-cent
-- line amounts can differ from the Python totals by under one cent per line.

CREATE TABLE IF NOT EXISTS `${dataset}.billing_invoice_lines` (
    invoice_id STRING NOT NULL,
    row_index INT64 NOT NULL,
    source_id STRING NOT NULL,
    period_start STRING NOT NULL,
    period_end STRING NOT NULL,
    currency STRING NOT NULL,
    service STRING NOT NULL,
    region STRING NOT NULL,
    sku STRING NOT NULL,
    pricing_model STRING NOT NULL,
    term STRING NOT NULL,
    purchased_qty FLOAT64,
    used_qty FLOAT64,
    quantity_unit STRING,
    gross_cost_cents INT64 NOT NULL,
    credit_cents INT64 NOT NULL,
    net_cost_cents INT64 NOT NULL,
    line_type STRING NOT NULL,
    adjustment_kind STRING,
    include_flag INT64 NOT NULL,
    unsupported_sku INT64 NOT NULL,
    evidence_class STRING NOT NULL
);

CREATE TABLE IF NOT EXISTS `${dataset}.billing_printed_totals` (
    invoice_id STRING NOT NULL,
    printed_total_cents INT64
);

CREATE OR REPLACE VIEW `${dataset}.v_billing_cash_reconciliation` AS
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
FROM `${dataset}.billing_invoice_lines` AS l
LEFT JOIN (
    -- one printed total per invoice even where uniqueness is not enforced (BigQuery)
    SELECT invoice_id, MAX(printed_total_cents) AS printed_total_cents
    FROM `${dataset}.billing_printed_totals` GROUP BY invoice_id
) AS p ON p.invoice_id = l.invoice_id
WHERE l.include_flag = 1
GROUP BY l.invoice_id;

CREATE OR REPLACE VIEW `${dataset}.v_billing_commitment_metrics` AS
WITH accel AS (
    SELECT * FROM `${dataset}.billing_invoice_lines`
    WHERE include_flag = 1 AND line_type = 'charge' AND unsupported_sku = 0 AND service = 'accelerator'
),
committed AS (
    SELECT invoice_id, sku, region, term,
           CASE WHEN COUNT(purchased_qty) = COUNT(*) THEN SUM(purchased_qty) END AS committed_qty,
           -- a missing quantity makes the aggregate unknown (NULL), as in Python
           CASE WHEN COUNT(used_qty) = COUNT(*) THEN SUM(used_qty) END AS used_qty,
           SUM(gross_cost_cents) AS committed_cost_cents
    FROM accel WHERE pricing_model = 'committed'
    GROUP BY invoice_id, sku, region, term
),
od AS (
    SELECT invoice_id, sku, region,
           CASE WHEN COUNT(used_qty) = COUNT(*) THEN SUM(used_qty) END AS od_qty,
           SUM(gross_cost_cents) AS od_cost_cents
    FROM accel WHERE pricing_model IN ('on_demand', 'spot')
    GROUP BY invoice_id, sku, region
),
joined AS (
    SELECT c.*, CASE WHEN o.invoice_id IS NULL THEN 0 ELSE o.od_qty END AS od_qty, o.od_cost_cents,
           CASE WHEN c.committed_qty IS NULL OR c.used_qty IS NULL THEN NULL
                WHEN c.committed_qty - c.used_qty > 0 THEN c.committed_qty - c.used_qty ELSE 0 END AS paid_idle_qty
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
    CASE WHEN paid_idle_qty IS NULL OR od_qty IS NULL THEN NULL WHEN paid_idle_qty < od_qty THEN paid_idle_qty ELSE od_qty END AS overlap_ceiling_qty,
    (CASE WHEN paid_idle_qty IS NULL OR od_qty IS NULL THEN NULL WHEN paid_idle_qty < od_qty THEN paid_idle_qty ELSE od_qty END)
        * od_cost_cents / NULLIF(od_qty, 0) AS overlap_ceiling_value_cents
FROM joined;

CREATE OR REPLACE VIEW `${dataset}.v_billing_spend_by_service` AS
SELECT invoice_id, service,
       SUM(CASE
             WHEN line_type = 'adjustment' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN 0
             WHEN line_type = 'charge' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN gross_cost_cents
             ELSE net_cost_cents END) AS comparison_cents
FROM `${dataset}.billing_invoice_lines`
WHERE include_flag = 1
GROUP BY invoice_id, service;
