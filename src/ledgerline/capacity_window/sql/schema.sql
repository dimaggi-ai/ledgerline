-- Capacity Window store (SQLite). Rows are added, never changed. store.py adds one trigger per
-- table that refuses UPDATE and DELETE. Times are ISO-8601 UTC text, so they compare as strings.
-- Logs and weekly figures carry their evidence label in nodes, decisions in runs.

CREATE TABLE evidence_classes (
    evidence_class TEXT PRIMARY KEY,
    strength INTEGER NOT NULL UNIQUE
);
INSERT INTO evidence_classes VALUES ('SIMULATED', 0), ('MEASURED', 1), ('PRODUCTION_QUALIFIED', 2);

CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    parent_run_id TEXT REFERENCES runs (run_id),
    kind TEXT NOT NULL CHECK (kind IN ('block', 'plan')),
    scenario_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    seed INTEGER,
    paths INTEGER,
    state TEXT NOT NULL,            -- JSON: rights already held on that day
    input_digest TEXT NOT NULL,     -- covers every input in view, the seed, the state and the register version
    source_revision TEXT NOT NULL,
    change_note TEXT NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class) -- weakest input in view; covers every table keyed by run_id
);

-- Everything that can be traced. time_utc is when a fact became known, or a calculation's cutoff.
CREATE TABLE nodes (
    seq INTEGER PRIMARY KEY,
    node_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('input', 'calculation', 'approval', 'event', 'occupancy', 'supply', 'charge', 'transfer', 'weekly')),
    time_utc TEXT NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class)
);

CREATE TABLE lineage_edges (
    parent_id TEXT NOT NULL REFERENCES nodes (node_id),
    child_id TEXT NOT NULL REFERENCES nodes (node_id),
    PRIMARY KEY (parent_id, child_id)
);
CREATE INDEX lineage_by_child ON lineage_edges (child_id);

CREATE TRIGGER lineage_runs_forward BEFORE INSERT ON lineage_edges
WHEN (SELECT seq FROM nodes WHERE node_id = NEW.parent_id) >= (SELECT seq FROM nodes WHERE node_id = NEW.child_id)
BEGIN SELECT RAISE(ABORT, 'a result can only use rows stored before it'); END;

CREATE TRIGGER lineage_no_future BEFORE INSERT ON lineage_edges
WHEN (SELECT time_utc FROM nodes WHERE node_id = NEW.parent_id) > (SELECT time_utc FROM nodes WHERE node_id = NEW.child_id)
BEGIN SELECT RAISE(ABORT, 'input was not yet known at the cutoff'); END;

CREATE TRIGGER lineage_evidence BEFORE INSERT ON lineage_edges
WHEN (SELECT strength FROM nodes JOIN evidence_classes USING (evidence_class) WHERE node_id = NEW.parent_id)
   < (SELECT strength FROM nodes JOIN evidence_classes USING (evidence_class) WHERE node_id = NEW.child_id)
BEGIN SELECT RAISE(ABORT, 'a result cannot claim stronger evidence than its inputs'); END;

CREATE TABLE inputs (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    scenario_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    field TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    value TEXT NOT NULL,            -- JSON
    unit TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('observed', 'simulated', 'assumed', 'derived')),
    source_ref TEXT NOT NULL,
    event_time_utc TEXT NOT NULL,
    known_at_utc TEXT NOT NULL,
    grain TEXT NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    UNIQUE (scenario_id, record_id, field, version)
);

CREATE TABLE formulas (
    formula_id TEXT NOT NULL,
    formula_version TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    unit TEXT NOT NULL,
    inputs TEXT NOT NULL,
    constraint_id TEXT,
    code TEXT NOT NULL,             -- path and line
    PRIMARY KEY (formula_id, formula_version)
);

CREATE TABLE calculations (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    name TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    decision_id TEXT NOT NULL,
    as_of_utc TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    input_record_ids TEXT NOT NULL, -- JSON list of source rows, near and far
    formula_id TEXT NOT NULL,
    formula_version TEXT NOT NULL,
    value,                          -- number, text, or NULL when it cannot be stated
    unit TEXT NOT NULL,
    constraint_id TEXT,
    source_revision TEXT NOT NULL,
    seed INTEGER,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    UNIQUE (run_id, name),
    FOREIGN KEY (formula_id, formula_version) REFERENCES formulas (formula_id, formula_version)
);

CREATE TABLE forecast_vintages (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    demand_id TEXT NOT NULL,        -- TOTAL is summed path by path, so its bands are not sums of bands
    period TEXT NOT NULL CHECK (period IN ('week', 'month', 'quarter')),
    start_week INTEGER NOT NULL,
    weeks INTEGER NOT NULL CHECK (weeks >= 1),
    label TEXT NOT NULL,
    region TEXT, eligible_sites TEXT, owner TEXT, workload TEXT, model TEXT, device_class TEXT, fabric TEXT,
    unit TEXT NOT NULL,
    p10 REAL NOT NULL, p50 REAL NOT NULL, p90 REAL NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    PRIMARY KEY (run_id, demand_id, period, start_week),
    CHECK (p10 <= p50 AND p50 <= p90)
);

CREATE TABLE offers (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    offer_id TEXT NOT NULL,
    kind TEXT NOT NULL, site TEXT NOT NULL, device_class TEXT NOT NULL, fabric TEXT NOT NULL, islands TEXT NOT NULL,
    ready_week INTEGER, qualified_ready_week INTEGER, term_weeks INTEGER, sign_by_week INTEGER, expiry_week INTEGER, lead_weeks INTEGER,
    usd_per_device_hour REAL, firm_usd REAL, premium_usd REAL, strike_usd REAL, slip_relief INTEGER,
    PRIMARY KEY (run_id, offer_id)
);

CREATE TABLE gates (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    offer_id TEXT NOT NULL,
    judged_by TEXT NOT NULL,        -- capacity_window, or the host gate it is compared with
    demand_case TEXT NOT NULL,      -- demand level the check was made at
    constraint_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pass', 'fail', 'unresolved')),
    is_primary INTEGER NOT NULL CHECK (is_primary IN (0, 1)),
    required TEXT, available TEXT, gap TEXT, unit TEXT NOT NULL, repair TEXT NOT NULL,
    PRIMARY KEY (run_id, offer_id, judged_by, demand_case, constraint_id)
);

CREATE TABLE plan (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    portfolio TEXT NOT NULL,
    cost_rank INTEGER,              -- NULL when a limit is not met
    chosen INTEGER NOT NULL CHECK (chosen IN (0, 1)),
    use_reservation_when TEXT NOT NULL,
    expected_cost_usd REAL NOT NULL, expected_cash_usd REAL NOT NULL, expected_loss_usd REAL NOT NULL,
    committed_usd REAL NOT NULL, cost_p90_usd REAL NOT NULL,
    miss_if_approved REAL NOT NULL, unserved_share REAL NOT NULL,
    paid_device_hours REAL NOT NULL, useful_device_hours REAL NOT NULL,
    research_short_hours REAL NOT NULL, internal_short_hours REAL NOT NULL,
    limits_not_met TEXT NOT NULL,
    PRIMARY KEY (run_id, portfolio)
);

CREATE TABLE decisions (
    run_id TEXT PRIMARY KEY REFERENCES runs (run_id),
    decision_id TEXT NOT NULL,
    decided_on TEXT NOT NULL,
    action TEXT NOT NULL,
    runner_up TEXT,
    reason TEXT NOT NULL,
    review_when TEXT NOT NULL,
    approver_status TEXT NOT NULL DEFAULT 'no person has approved this'
);

CREATE TABLE decision_scores (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,           -- why it is ruled out, or empty
    repair TEXT NOT NULL,           -- smallest change that would let it back in
    cost_rank INTEGER,
    expected_cost_usd REAL, expected_cash_usd REAL, expected_loss_usd REAL,
    miss_probability REAL, worst_cash_usd REAL, worst_cost_usd REAL,
    PRIMARY KEY (run_id, action)
);

-- Questions asked about a stored decision: move one input, or drop one assumption. Hypothetical, so
-- nothing here is an input to a later run.
CREATE TABLE what_ifs (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    question TEXT NOT NULL,
    setting TEXT NOT NULL,          -- what was moved
    result TEXT NOT NULL,           -- name of the figure
    value,
    unit TEXT NOT NULL,
    PRIMARY KEY (run_id, question, setting, result)
);

-- Cash only. Business loss lives in decision_scores and plan, and never here.
CREATE TABLE cash_flows (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    action TEXT NOT NULL,
    branch TEXT NOT NULL,           -- the future or the use of the reservation this payment belongs to
    probability REAL CHECK (probability BETWEEN 0 AND 1),
    contract TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind NOT LIKE '%loss%' AND kind <> 'depreciation'),
    week INTEGER NOT NULL,
    due_on TEXT NOT NULL,
    usd REAL NOT NULL,
    PRIMARY KEY (run_id, action, branch, contract, kind, week)
);

-- plan: where one coherent future puts each piece of work. grant: hours a team was approved for.
-- transfer: a recorded move between teams, one negative row and one positive.
CREATE TABLE allocations (
    allocation_id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES nodes (node_id),
    basis TEXT NOT NULL CHECK (basis IN ('plan', 'grant', 'transfer')),
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    week INTEGER NOT NULL,
    site TEXT NOT NULL,
    owner TEXT NOT NULL,
    demand_id TEXT NOT NULL,
    priority INTEGER,
    device_hours REAL NOT NULL CHECK (basis = 'transfer' OR device_hours >= 0),
    peak_devices REAL,
    expires_week INTEGER,
    UNIQUE (basis, run_id, week, site, demand_id)
);

-- Every installed device-hour is in exactly one state. The check is the ledger's closing balance.
CREATE TABLE capacity_states (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    site TEXT NOT NULL,
    week INTEGER NOT NULL,
    installed REAL NOT NULL, unavailable REAL NOT NULL, blocked_by_power REAL NOT NULL,
    protected_idle REAL NOT NULL, other_idle REAL NOT NULL, occupied_useful REAL NOT NULL, occupied_overhead REAL NOT NULL,
    PRIMARY KEY (run_id, site, week),
    CHECK (min(unavailable, blocked_by_power, protected_idle, other_idle, occupied_useful, occupied_overhead) >= 0),
    CHECK (abs(installed - unavailable - blocked_by_power - protected_idle - other_idle - occupied_useful - occupied_overhead) < 1e-6)
);

CREATE TABLE events (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    event_id TEXT NOT NULL UNIQUE,
    week INTEGER NOT NULL,
    demand_id TEXT NOT NULL,        -- one ID for the life of a piece of work; a retry keeps it
    work_id TEXT NOT NULL,
    team TEXT NOT NULL,
    site TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('requested', 'retry', 'admitted', 'queued', 'completed', 'rejected', 'abandoned')),
    device_hours REAL NOT NULL CHECK (device_hours >= 0),
    event_time_utc TEXT NOT NULL,
    known_at_utc TEXT NOT NULL,
    CHECK (event_time_utc <= known_at_utc)
);
CREATE UNIQUE INDEX one_request_per_demand ON events (demand_id) WHERE status = 'requested';

CREATE TABLE occupancy (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    week INTEGER NOT NULL, site TEXT NOT NULL, team TEXT NOT NULL,
    occupied_hours REAL,            -- NULL when it was not measured
    quality TEXT NOT NULL CHECK (quality IN ('complete', 'missing')),
    known_at_utc TEXT NOT NULL,
    UNIQUE (week, site, team),
    CHECK ((occupied_hours IS NULL) = (quality = 'missing'))
);

CREATE TABLE supply (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    week INTEGER NOT NULL, site TEXT NOT NULL,
    planned_usable_hours REAL NOT NULL, actual_usable_hours REAL NOT NULL,
    known_at_utc TEXT NOT NULL,
    UNIQUE (week, site)
);

CREATE TABLE support_charges (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    week INTEGER NOT NULL, item TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('accelerator', 'support')),
    driver TEXT, quantity REAL, unit TEXT, usd_per_unit REAL,
    amount REAL NOT NULL,
    known_at_utc TEXT NOT NULL,
    UNIQUE (week, item)
);

CREATE TABLE weekly_variances (
    node_id TEXT PRIMARY KEY REFERENCES nodes (node_id),
    week INTEGER NOT NULL,
    version INTEGER NOT NULL,       -- a late correction adds a version and leaves the first one alone
    cutoff_utc TEXT NOT NULL,
    approved_in_week INTEGER NOT NULL,
    measure TEXT NOT NULL REFERENCES formulas (name),
    scope TEXT NOT NULL,
    planned REAL, actual REAL, variance REAL,
    unit TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'flag', 'unknown', 'lower bound')),
    detail TEXT NOT NULL,
    UNIQUE (week, version, measure, scope)
);

CREATE TABLE exceptions (
    exception_id TEXT PRIMARY KEY,
    raised_by TEXT NOT NULL REFERENCES weekly_variances (node_id),
    week INTEGER NOT NULL, measure TEXT NOT NULL, scope TEXT NOT NULL,
    observation TEXT NOT NULL, likely_cause TEXT NOT NULL, uncertainty TEXT NOT NULL,
    owner_role TEXT NOT NULL, action TEXT NOT NULL, due_on TEXT NOT NULL, validation TEXT NOT NULL
);

CREATE TABLE backtest_scores (
    forecaster TEXT NOT NULL,
    horizon_weeks INTEGER NOT NULL,
    grouped_by TEXT NOT NULL,       -- all, regime, slice or stage
    group_name TEXT NOT NULL,
    origins INTEGER NOT NULL, slices INTEGER NOT NULL, left_out INTEGER NOT NULL,
    actual_hours REAL, absolute_error_hours REAL, wape REAL, bias REAL,
    coverage REAL, width_hours REAL, quantile_loss REAL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    PRIMARY KEY (forecaster, horizon_weeks, grouped_by, group_name)
);

CREATE TABLE policy_scores (
    forecaster TEXT NOT NULL, rule TEXT NOT NULL,
    prices TEXT NOT NULL, regime TEXT NOT NULL,
    worlds INTEGER NOT NULL,
    cost_usd REAL NOT NULL, cash_usd REAL NOT NULL, loss_usd REAL NOT NULL,
    unserved_hours REAL NOT NULL, idle_paid_hours REAL NOT NULL, runs_missed REAL NOT NULL,
    firm_blocks REAL NOT NULL, reserved_blocks REAL NOT NULL, exercised_blocks REAL NOT NULL,
    cost_p95_usd REAL NOT NULL, cost_worst_usd REAL NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    PRIMARY KEY (forecaster, rule, prices, regime)
);

-- a minus b on the same worlds or trials, with a 95% interval. Below zero means a is cheaper.
CREATE TABLE policy_comparisons (
    question TEXT NOT NULL, setting TEXT NOT NULL, a TEXT NOT NULL, b TEXT NOT NULL,
    difference REAL NOT NULL, low REAL NOT NULL, high REAL NOT NULL, unit TEXT NOT NULL,
    low_by_world REAL NOT NULL, high_by_world REAL NOT NULL,  -- as first registered, too narrow when worlds share a seed
    samples INTEGER NOT NULL, seeds INTEGER NOT NULL, verdict TEXT NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    PRIMARY KEY (question, setting, a, b)
);

-- One run, one block, one right: mean cost in units of the firm price.
CREATE TABLE single_run_scores (
    setting TEXT NOT NULL, rule TEXT NOT NULL, trials INTEGER NOT NULL, mean_cost REAL NOT NULL,
    evidence_class TEXT NOT NULL REFERENCES evidence_classes (evidence_class),
    PRIMARY KEY (setting, rule)
);

-- Three views, for reading this file with any SQLite tool. They store nothing.

-- The raw rows behind each decision. Filter by run_id to trace back, by input to see what a row reaches.
CREATE VIEW v_decision_inputs AS
WITH RECURSIVE behind (run_id, node_id) AS (
    SELECT run_id, node_id FROM calculations WHERE name IN ('block_qualification', 'recommendation', 'review.action', 'plan.recommendation')
    UNION
    SELECT b.run_id, e.parent_id FROM behind AS b JOIN lineage_edges AS e ON e.child_id = b.node_id
)
SELECT b.run_id, i.record_id || '.' || i.field AS input, i.version, i.value, i.unit, i.source_type, i.source_ref, i.known_at_utc, i.evidence_class, b.node_id
FROM behind AS b JOIN inputs AS i USING (node_id);

-- Every weekly figure once, in its newest version.
CREATE VIEW v_weekly_variances AS
SELECT v.* FROM weekly_variances AS v
WHERE v.version = (SELECT MAX(w.version) FROM weekly_variances AS w WHERE w.week = v.week AND w.measure = v.measure AND w.scope = v.scope);

-- Support charges tied to a real driver, by week. A charge counts as mapped only if its driver,
-- quantity and rate are all present and multiply to the amount. Credits never lift the ratio.
CREATE VIEW v_spend_coverage AS
WITH judged AS (
    SELECT week, item, amount,
           CASE
               WHEN driver IS NULL THEN 'no driver named'
               WHEN quantity IS NULL OR usd_per_unit IS NULL THEN 'driver has no quantity or rate'
               WHEN ABS(quantity * usd_per_unit - amount) > 0.01 THEN 'quantity times rate does not equal the charge'
           END AS problem
    FROM support_charges
    WHERE kind = 'support' AND amount >= 0
),
totals AS (
    SELECT week, SUM(amount) AS support_usd,
           SUM(CASE WHEN problem IS NULL THEN amount ELSE 0 END) AS mapped_usd,
           GROUP_CONCAT(CASE WHEN problem IS NOT NULL THEN item END, ', ') AS unmapped_items
    FROM judged GROUP BY week
)
SELECT week, support_usd, mapped_usd, support_usd - mapped_usd AS unmapped_usd,
       CASE WHEN support_usd = 0 THEN 'not_applicable' ELSE mapped_usd / support_usd END AS coverage,
       CASE WHEN support_usd = 0 THEN 'not_applicable' WHEN mapped_usd >= 0.80 * support_usd THEN 'pass' ELSE 'fail' END AS planning_target_80,
       CASE WHEN support_usd = 0 THEN 'not_applicable' WHEN mapped_usd >= 0.85 * support_usd THEN 'pass' ELSE 'fail' END AS host_check_85,
       unmapped_items
FROM totals;
