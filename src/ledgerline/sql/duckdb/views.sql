-- Ledgerline DuckDB Dialect Schema & Analytical Views
-- Uses native DuckDB types (INTEGER, VARCHAR, DOUBLE).

CREATE TABLE IF NOT EXISTS capacity_conservation (
    week INTEGER NOT NULL,
    family VARCHAR NOT NULL,
    installed DOUBLE NOT NULL,
    unavailable_down DOUBLE NOT NULL,
    unavailable_standby DOUBLE NOT NULL,
    fragmentation_unplaceable DOUBLE NOT NULL,
    exposed_collectives DOUBLE NOT NULL,
    checkpoint_stalls DOUBLE NOT NULL,
    failure_rework DOUBLE NOT NULL,
    warm_spares DOUBLE NOT NULL,
    productive DOUBLE NOT NULL,
    evidence_class VARCHAR NOT NULL,
    PRIMARY KEY (week, family)
);

CREATE TABLE IF NOT EXISTS weekly_plan_vs_reality (
    week INTEGER NOT NULL,
    family VARCHAR NOT NULL,
    planned_demand_hours DOUBLE NOT NULL,
    observed_demand_hours DOUBLE NOT NULL,
    vendor_slip_hours DOUBLE NOT NULL,
    true_demand_error_hours DOUBLE NOT NULL,
    raw_occupancy_gap_hours DOUBLE NOT NULL,
    baseline_contaminated INTEGER NOT NULL,
    anomaly_count INTEGER NOT NULL,
    evidence_class VARCHAR NOT NULL,
    PRIMARY KEY (week, family)
);

CREATE TABLE IF NOT EXISTS non_accel_costs (
    week INTEGER NOT NULL PRIMARY KEY,
    tier1_nvme_checkpoint_usd DOUBLE NOT NULL,
    tier2_durable_retention_usd DOUBLE NOT NULL,
    cross_cloud_egress_usd DOUBLE NOT NULL,
    host_cpu_sandboxes_usd DOUBLE NOT NULL,
    unmapped_shared_overhead_usd DOUBLE NOT NULL,
    mapped_non_accel_usd DOUBLE NOT NULL,
    total_non_accel_usd DOUBLE NOT NULL,
    evidence_class VARCHAR NOT NULL
);

CREATE TABLE IF NOT EXISTS weekly_forecast_actuals (
    week INTEGER NOT NULL PRIMARY KEY,
    forecast_hours DOUBLE NOT NULL,
    actual_hours DOUBLE NOT NULL,
    hourly_fixed_usd DOUBLE NOT NULL,
    hourly_spot_usd DOUBLE NOT NULL,
    spot_cap_hours DOUBLE NOT NULL,
    starvation_cost_per_hour DOUBLE NOT NULL,
    alpha_under DOUBLE NOT NULL,
    alpha_over DOUBLE NOT NULL,
    evidence_class VARCHAR NOT NULL
);

CREATE VIEW IF NOT EXISTS v_capacity_conservation AS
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
FROM capacity_conservation;

CREATE VIEW IF NOT EXISTS v_weekly_plan_vs_reality AS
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
FROM weekly_plan_vs_reality;

CREATE VIEW IF NOT EXISTS v_non_accel_cost_attribution AS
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
FROM non_accel_costs;

CREATE VIEW IF NOT EXISTS v_forecast_error_metrics AS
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
FROM weekly_forecast_actuals;
