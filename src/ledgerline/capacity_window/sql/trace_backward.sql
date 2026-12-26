-- Everything one value was built from, down to the raw rows. Parameter: :node
WITH RECURSIVE up (node_id, steps) AS (
    SELECT :node, 0
    UNION
    SELECT e.parent_id, up.steps + 1 FROM up JOIN lineage_edges AS e ON e.child_id = up.node_id
)
SELECT MIN(up.steps) AS steps, n.node_id, n.kind,
       COALESCE(c.value, i.value) AS value,
       COALESCE(c.unit, i.unit) AS unit,
       COALESCE(c.formula_id || ' ' || f.expression, i.source_ref) AS comes_from,
       f.code, n.time_utc, n.evidence_class
FROM up
JOIN nodes AS n USING (node_id)
LEFT JOIN calculations AS c USING (node_id)
LEFT JOIN formulas AS f ON f.formula_id = c.formula_id AND f.formula_version = c.formula_version
LEFT JOIN inputs AS i USING (node_id)
GROUP BY n.node_id
ORDER BY steps, n.seq;
