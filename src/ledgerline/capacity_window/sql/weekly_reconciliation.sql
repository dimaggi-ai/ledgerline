-- One week rebuilt from raw rows, as they stood at a cutoff. Parameters: :week, :cutoff
-- Demand is counted by unique request, supply by site, occupancy by team against its grant.
WITH known AS (
    SELECT * FROM events WHERE week <= :week AND known_at_utc <= :cutoff
),
asked AS (
    SELECT demand_id, work_id, team, device_hours FROM known WHERE status = 'requested' AND week = :week
),
ended AS (
    SELECT demand_id, status FROM known WHERE status IN ('completed', 'rejected', 'abandoned')
),
demand AS (
    SELECT a.work_id AS scope,
           SUM(a.device_hours) AS requested,
           SUM(CASE WHEN e.status = 'completed' THEN a.device_hours ELSE 0 END) AS completed,
           SUM(CASE WHEN e.status = 'rejected' THEN a.device_hours ELSE 0 END) AS rejected,
           SUM(CASE WHEN e.status = 'abandoned' THEN a.device_hours ELSE 0 END) AS abandoned,
           SUM(CASE WHEN e.status IS NULL THEN a.device_hours ELSE 0 END) AS still_queued
    FROM asked AS a LEFT JOIN ended AS e USING (demand_id)
    GROUP BY a.work_id
),
grants AS (
    SELECT owner AS team, SUM(device_hours) AS hours   -- approved hours plus recorded transfers
    FROM allocations
    WHERE basis IN ('grant', 'transfer') AND week = :week
    GROUP BY owner
)
SELECT 'demand' AS part, scope, requested AS amount, completed, rejected, abandoned, still_queued, NULL AS variance,
       CASE WHEN ABS(requested - completed - rejected - abandoned - still_queued) < 1e-6 THEN 'balanced' ELSE 'OUT OF BALANCE' END AS note
FROM demand
UNION ALL
SELECT 'supply', site, actual_usable_hours, NULL, NULL, NULL, NULL, actual_usable_hours - planned_usable_hours, 'actual minus planned'
FROM supply WHERE week = :week AND known_at_utc <= :cutoff
UNION ALL
SELECT 'occupancy', o.team, o.occupied_hours, NULL, NULL, NULL, NULL, o.occupied_hours - g.hours,
       CASE WHEN g.team IS NULL THEN 'no grant this week' WHEN o.occupied_hours IS NULL THEN 'not measured' ELSE 'occupied minus grant and recorded transfers' END
FROM occupancy AS o LEFT JOIN grants AS g ON g.team = o.team
WHERE o.week = :week AND o.known_at_utc <= :cutoff
ORDER BY part, scope;
