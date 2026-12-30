-- Everything that depends on one row, up to the decisions. Parameter: :node
WITH RECURSIVE down (node_id, steps) AS (
    SELECT :node, 0
    UNION
    SELECT e.child_id, down.steps + 1 FROM down JOIN lineage_edges AS e ON e.parent_id = down.node_id
)
SELECT MIN(down.steps) AS steps, n.node_id, n.kind, c.run_id, c.name, c.value, c.unit, c.formula_id, n.time_utc
FROM down
JOIN nodes AS n USING (node_id)
LEFT JOIN calculations AS c USING (node_id)
GROUP BY n.node_id
ORDER BY steps, n.seq;
