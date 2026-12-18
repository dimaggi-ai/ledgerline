-- Ledgerline billing reference views (BigQuery). SIMULATED fixtures only. Replace ${dataset}. Unverified here (no BigQuery access).
-- Money is stored as integer cents; quantities as FLOAT64 in their declared unit.
-- Zero denominators yield NULL via NULLIF, never NaN or an error string.
-- One optional input per invoice/SKU/region. Reserve quantities use the SKU's unit.
-- Price known usage from billed gross. For missing or zero usage, break-even
-- falls back to the sole distinct quoted on-demand/spot rate, then the catalog.
-- Supply normalized, whole-cent line amounts. Derived values use floating point.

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

CREATE TABLE IF NOT EXISTS `${dataset}.billing_commitment_inputs` (
    invoice_id STRING NOT NULL,
    sku STRING NOT NULL,
    region STRING NOT NULL,
    reserve_qty FLOAT64 NOT NULL,
    declared_rate_cents FLOAT64,
    catalog_rate_cents FLOAT64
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
    -- Use millionths internally so ordinary fractional hours have integral
    -- numerators at half-cent boundaries. Retain finer precision when present.
    SELECT invoice_id, sku, region, term, pricing_model, gross_cost_cents,
           CASE WHEN ROUND(purchased_qty * 1e6) / 1e6 = purchased_qty THEN ROUND(purchased_qty * 1e6)
                ELSE purchased_qty * 1e6 END AS purchased_qty,
           CASE WHEN ROUND(used_qty * 1e6) / 1e6 = used_qty THEN ROUND(used_qty * 1e6)
                ELSE used_qty * 1e6 END AS used_qty
    FROM `${dataset}.billing_invoice_lines`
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
inputs AS (
    -- Collapse duplicate input keys without multiplying terms on unconstrained engines.
    -- An invalid or ambiguous reserve makes the affected reusable pool unknown.
    SELECT invoice_id, sku, region,
           CASE WHEN COUNT(*) = 1 AND MIN(reserve_qty) >= 0 THEN
               CASE WHEN ROUND(MIN(reserve_qty) * 1e6) / 1e6 = MIN(reserve_qty) THEN ROUND(MIN(reserve_qty) * 1e6)
                    ELSE MIN(reserve_qty) * 1e6 END
           END AS reserve_qty,
           CASE WHEN COUNT(*) = 1 THEN MIN(declared_rate_cents) END AS declared_rate_cents,
           CASE WHEN COUNT(*) = 1 THEN MIN(catalog_rate_cents) END AS catalog_rate_cents
    FROM `${dataset}.billing_commitment_inputs`
    GROUP BY invoice_id, sku, region
),
joined AS (
    SELECT c.*, CASE WHEN o.invoice_id IS NULL THEN 0 ELSE o.od_qty END AS od_qty, o.od_cost_cents,
           CASE WHEN i.invoice_id IS NULL THEN 0 ELSE i.reserve_qty END AS reserve_qty,
           COALESCE(o.od_cost_cents / NULLIF(o.od_qty / 1e6, 0), i.declared_rate_cents,
                    i.catalog_rate_cents) AS od_rate_cents,
           CASE WHEN c.committed_qty IS NULL OR c.used_qty IS NULL THEN NULL
                WHEN c.committed_qty > c.used_qty THEN c.committed_qty - c.used_qty ELSE 0 END AS paid_idle_qty
    FROM committed AS c
    LEFT JOIN od AS o ON o.invoice_id = c.invoice_id AND o.sku = c.sku AND o.region = c.region
    LEFT JOIN inputs AS i ON i.invoice_id = c.invoice_id AND i.sku = c.sku AND i.region = c.region
),
prefix AS (
    -- Unknown idle spends neither pool. Sort by term exactly as commitment_metrics does.
    SELECT j.*, COALESCE(SUM(paid_idle_qty) OVER (
               PARTITION BY invoice_id, sku, region ORDER BY term
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS prior_idle
    FROM joined AS j
),
allocated AS (
    -- Earlier idle first takes the reserve, then takes from the single demand pool.
    SELECT p.*,
           CASE WHEN reserve_qty IS NULL THEN NULL
                WHEN paid_idle_qty IS NULL OR prior_idle >= reserve_qty THEN 0
                WHEN reserve_qty - prior_idle < paid_idle_qty THEN reserve_qty - prior_idle
                ELSE paid_idle_qty END AS reliability_reserve_qty,
           CASE WHEN prior_idle <= reserve_qty THEN od_qty
                ELSE od_qty - (prior_idle - reserve_qty) END AS remaining_od
    FROM prefix AS p
),
reusable AS (
    SELECT a.*, paid_idle_qty - reliability_reserve_qty AS reusable_idle_qty FROM allocated AS a
),
capped AS (
    SELECT r.*,
           CASE WHEN prior_idle > reserve_qty THEN prior_idle - reserve_qty ELSE 0 END AS prior_reusable,
           CASE WHEN od_qty = 0 THEN 0
                WHEN reusable_idle_qty IS NULL OR remaining_od IS NULL THEN NULL
                WHEN remaining_od <= 0 THEN 0
                WHEN reusable_idle_qty < remaining_od THEN reusable_idle_qty
                ELSE remaining_od END AS overlap_ceiling_qty
    FROM reusable AS r
)
SELECT
    invoice_id, sku, region, term,
    committed_qty / 1e6 AS committed_qty, used_qty / 1e6 AS used_qty, committed_cost_cents,
    ROUND(used_qty / NULLIF(committed_qty, 0), 4) AS utilization,
    paid_idle_qty / 1e6 AS paid_idle_qty,
    ROUND(paid_idle_qty * committed_cost_cents / NULLIF(committed_qty, 0)) AS paid_idle_value_cents,
    ROUND(committed_cost_cents / 100.0 / NULLIF(used_qty / 1e6, 0), 4) AS effective_rate_per_used_unit,
    ROUND(committed_cost_cents / NULLIF(committed_qty / 1e6, 0) / NULLIF(od_rate_cents, 0), 4) AS break_even_utilization,
    od_qty / 1e6 AS od_qty, overlap_ceiling_qty / 1e6 AS overlap_ceiling_qty,
    -- Price the cumulative overlap and subtract the previous rounded total.
    -- Every positive allocation starts before the demand cap. Keep the billed
    -- cents in the numerator until division so half cents round up only once.
    CASE WHEN overlap_ceiling_qty = 0 THEN 0
         ELSE ROUND((prior_reusable + overlap_ceiling_qty) * od_cost_cents / NULLIF(od_qty, 0))
            - ROUND(prior_reusable * od_cost_cents / NULLIF(od_qty, 0))
    END AS overlap_ceiling_value_cents,
    reliability_reserve_qty / 1e6 AS reliability_reserve_qty, reusable_idle_qty / 1e6 AS reusable_idle_qty
FROM capped;

CREATE OR REPLACE VIEW `${dataset}.v_billing_spend_by_service` AS
SELECT invoice_id, service,
       SUM(CASE
             WHEN line_type = 'adjustment' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN 0
             WHEN line_type = 'charge' AND adjustment_kind IN ('provider_one_off_credit', 'provider_one_off_charge') THEN gross_cost_cents
             ELSE net_cost_cents END) AS comparison_cents
FROM `${dataset}.billing_invoice_lines`
WHERE include_flag = 1
GROUP BY invoice_id, service;
