-- What differs between two runs: input rows first, then every value that moved. Parameters: :before, :after
WITH seen AS (
    SELECT r.run_id, i.record_id || '.' || i.field AS name, i.value, i.unit, i.node_id, i.source_ref,
           ROW_NUMBER() OVER (PARTITION BY r.run_id, i.record_id, i.field ORDER BY i.version DESC) AS newest
    FROM runs AS r JOIN inputs AS i ON i.scenario_id = r.scenario_id AND i.known_at_utc <= r.as_of_utc
    WHERE r.run_id IN (:before, :after)
),
facts AS (
    SELECT run_id, 'input' AS kind, name, value, unit, node_id, source_ref AS comes_from FROM seen WHERE newest = 1
    UNION ALL
    SELECT c.run_id, 'calculation', c.name, c.value, c.unit, c.node_id, f.code
    FROM calculations AS c JOIN formulas AS f USING (formula_id, formula_version)
    WHERE c.run_id IN (:before, :after)
),
names AS (SELECT DISTINCT kind, name FROM facts)
SELECT n.kind, n.name, a.value AS before, b.value AS after, COALESCE(a.unit, b.unit) AS unit,
       COALESCE(b.comes_from, a.comes_from) AS comes_from, a.node_id AS before_id, b.node_id AS after_id
FROM names AS n
LEFT JOIN facts AS a ON a.run_id = :before AND a.kind = n.kind AND a.name = n.name
LEFT JOIN facts AS b ON b.run_id = :after AND b.kind = n.kind AND b.name = n.name
WHERE a.value IS NOT b.value
ORDER BY n.kind DESC, n.name;
