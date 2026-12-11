-- Ledgerline BigQuery Standard SQL Schema & Analytical Views
-- Uses native BigQuery types (INT64, STRING, FLOAT64) and ${dataset}.table qualification.

CREATE TABLE IF NOT EXISTS `${dataset}.capacity_conservation` (
    week INT64 NOT NULL,
    family STRING NOT NULL,
    installed FLOAT64 NOT NULL,
    unavailable_down FLOAT64 NOT NULL,
    unavailable_standby FLOAT64 NOT NULL,
    fragmentation_unplaceable FLOAT64 NOT NULL,
    exposed_collectives FLOAT64 NOT NULL,
    checkpoint_stalls FLOAT64 NOT NULL,
    failure_rework FLOAT64 NOT NULL,
    warm_spares FLOAT64 NOT NULL,
    productive FLOAT64 NOT NULL,
    evidence_class STRING NOT NULL
);

CREATE TABLE IF NOT EXISTS `${dataset}.weekly_plan_vs_reality` (
    week INT64 NOT NULL,
    family STRING NOT NULL,
    planned_demand_hours FLOAT64 NOT NULL,
    observed_demand_hours FLOAT64 NOT NULL,
    vendor_slip_hours FLOAT64 NOT NULL,
    true_demand_error_hours FLOAT64 NOT NULL,
    raw_occupancy_gap_hours FLOAT64 NOT NULL,
    baseline_contaminated INT64 NOT NULL,
    anomaly_count INT64 NOT NULL,
    evidence_class STRING NOT NULL
);

CREATE TABLE IF NOT EXISTS `${dataset}.non_accel_costs` (
    week INT64 NOT NULL,
    tier1_nvme_checkpoint_usd FLOAT64 NOT NULL,
    tier2_durable_retention_usd FLOAT64 NOT NULL,
    cross_cloud_egress_usd FLOAT64 NOT NULL,
    host_cpu_sandboxes_usd FLOAT64 NOT NULL,
    unmapped_shared_overhead_usd FLOAT64 NOT NULL,
    mapped_non_accel_usd FLOAT64 NOT NULL,
    total_non_accel_usd FLOAT64 NOT NULL,
    evidence_class STRING NOT NULL
);

CREATE TABLE IF NOT EXISTS `${dataset}.weekly_forecast_actuals` (
    week INT64 NOT NULL,
    forecast_hours FLOAT64 NOT NULL,
    actual_hours FLOAT64 NOT NULL,
    hourly_fixed_usd FLOAT64 NOT NULL,
    hourly_spot_usd FLOAT64 NOT NULL,
    spot_cap_hours FLOAT64 NOT NULL,
    starvation_cost_per_hour FLOAT64 NOT NULL,
    alpha_under FLOAT64 NOT NULL,
    alpha_over FLOAT64 NOT NULL,
    evidence_class STRING NOT NULL
);

CREATE VIEW IF NOT EXISTS `${dataset}.v_capacity_conservation` AS
SELECT
    week,
    family,
    installed,
    (unavailable_down + unavailable_standby) AS fate_unavailable,
    (fragmentation_unplaceable + exposed_collectives + checkpoint_stalls + failure_rework) AS fate_unallocatable_overhead,
    warm_spares AS fate_reserve,
    productive AS fate_productive,
    (
        unavailable_down
        + unavailable_standby
        + fragmentation_unplaceable
        + exposed_collectives
        + checkpoint_stalls
        + failure_rework
        + warm_spares
        + productive
    ) AS accounted_accels,
    ABS(
        installed - (
            unavailable_down
            + unavailable_standby
            + fragmentation_unplaceable
            + exposed_collectives
            + checkpoint_stalls
            + failure_rework
            + warm_spares
            + productive
        )
    ) AS conservation_discrepancy,
    CASE WHEN installed > 0 THEN productive / installed ELSE 0.0 END AS goodput_ratio,
    evidence_class
FROM `${dataset}.capacity_conservation`;

CREATE VIEW IF NOT EXISTS `${dataset}.v_weekly_plan_vs_reality` AS
SELECT
    week,
    family,
    planned_demand_hours,
    observed_demand_hours,
    vendor_slip_hours,
    true_demand_error_hours,
    raw_occupancy_gap_hours,
    baseline_contaminated,
    anomaly_count,
    CASE
        WHEN observed_demand_hours > 0
        THEN ABS(true_demand_error_hours) / observed_demand_hours
        ELSE 0.0
    END AS weekly_abs_pct_error,
    evidence_class
FROM `${dataset}.weekly_plan_vs_reality`;

CREATE VIEW IF NOT EXISTS `${dataset}.v_non_accel_cost_attribution` AS
SELECT
    week,
    tier1_nvme_checkpoint_usd,
    tier2_durable_retention_usd,
    cross_cloud_egress_usd,
    host_cpu_sandboxes_usd,
    unmapped_shared_overhead_usd,
    mapped_non_accel_usd,
    total_non_accel_usd,
    CASE
        WHEN total_non_accel_usd > 0
        THEN mapped_non_accel_usd / total_non_accel_usd
        ELSE 1.0
    END AS non_accel_mapped_ratio,
    evidence_class
FROM `${dataset}.non_accel_costs`;

CREATE VIEW IF NOT EXISTS `${dataset}.v_forecast_error_metrics` AS
SELECT
    COUNT(*) AS week_count,
    SUM(actual_hours) AS total_actual_hours,
    SUM(forecast_hours) AS total_forecast_hours,
    CASE
        WHEN SUM(actual_hours) > 0
        THEN SUM(ABS(actual_hours - forecast_hours)) / SUM(actual_hours)
        ELSE 0.0
    END AS wape,
    CASE
        WHEN SUM(actual_hours) > 0
        THEN SUM(actual_hours - forecast_hours) / SUM(actual_hours)
        ELSE 0.0
    END AS signed_bias,
    AVG(ABS(actual_hours - forecast_hours)) AS mad,
    CASE
        WHEN AVG(ABS(actual_hours - forecast_hours)) > 1e-9
        THEN SUM(actual_hours - forecast_hours) / AVG(ABS(actual_hours - forecast_hours))
        ELSE 0.0
    END AS tracking_signal,
    SUM(
        CASE
            WHEN actual_hours > forecast_hours
            THEN alpha_under * (
                (
                    CASE
                        WHEN (actual_hours - forecast_hours) < spot_cap_hours
                        THEN (actual_hours - forecast_hours)
                        ELSE spot_cap_hours
                    END
                ) * hourly_spot_usd
                + (
                    CASE
                        WHEN (actual_hours - forecast_hours) > spot_cap_hours
                        THEN (actual_hours - forecast_hours - spot_cap_hours)
                        ELSE 0.0
                    END
                ) * starvation_cost_per_hour
            )
            ELSE alpha_over * (forecast_hours - actual_hours) * hourly_fixed_usd
        END
    ) AS asymmetric_cfe_usd
FROM `${dataset}.weekly_forecast_actuals`;
