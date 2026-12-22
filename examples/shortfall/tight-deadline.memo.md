# Capacity shortfall: example-1

Evidence: SIMULATED. Known at 2026-12-14T01:05:00Z. Window 2026-12-14T01:00:00Z to 2026-12-14T01:05:00Z.

## Decision

**Take the action below.**

- Action: finish-power-work, recable-node-3
- Added cost: USD 1300.00
- First waiting job finishes: 2026-12-14T05:35:00Z
- Assumes: An electrician is on site. Two spare ports exist on fabric A.

If nothing changes, these jobs miss their deadlines: job-2.

Billed idle in the window: USD 2.00 of USD 6.00. No contract line allows early release, so this money is not recoverable by handing capacity back.

This changes if:

- The work finishes more than 0.42 hours later than modeled.
- A deadline moves far enough for waiting to meet it.
- New work is submitted before the waiting work starts.

| Other option | Added cost | Why not |
|---|---|---|
| Wait | USD 0.00 | misses 1 deadline |
| recable-node-3 | USD 400.00 | misses 1 deadline |
| finish-power-work | USD 900.00 | misses 1 deadline |
| rent-two-nodes | USD 2400.00 | misses 1 deadline |

## What happened

Waiting work would have fitted with the late nodes arriving on time and all nodes at a site on one fabric.

More work was submitted per hour than in the earlier period.

| GPU-hours in the window | |
|---|---|
| Accepted | 2 |
| Held by jobs | 1.333333 |
| Useful, counted once per job | 0 |
| Idle while work waited | 0.666667 |
| Idle with no known work | 0 |
| Idle recovery reserve | 0 |
| Unmet | 1.333333 |

Jobs completed: 0. Nodes usable on their promised date: 3 of 4. Delivery plans accepted at first review: 1 of 1.

Replays place whole nodes in arrival order. They are modeled, not measured.

| Replay | Accepted GPU-hours | Jobs | Paid idle GPU-hours | Unmet GPU-hours | Bill (USD) |
|---|---|---|---|---|---|
| as delivered | 2 | 0 | 0.666667 | 1.333333 | 6.00 |
| every promised node usable on its promised date | 2.666667 | 0 | 1.333333 | 1.333333 | 8.00 |
| every node at a site on one qualifying fabric | 2 | 0 | 0.666667 | 1.333333 | 6.00 |
| every promised node usable on its promised date + every node at a site on one qualifying fabric | 2.666667 | 0 | 0 | 0 | 8.00 |

## Records

| Happened | Known | Record | Source | What |
|---|---|---|---|---|
| 2026-12-13T22:00:00Z | 2026-12-13T22:00:00Z | c-1 r1 | synthetic export | line-1 bills 3.00 per GPU-hour from acceptance |
| 2026-12-13T22:00:00Z | 2026-12-13T22:00:00Z | p-1 r1 | synthetic export | line-1 plan review 1: accepted |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | d-node-1 r1 | synthetic export | node-1 on fabric A: promised 2026-12-14T01:00:00Z, accepted 2026-12-14T00:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | d-node-2 r1 | synthetic export | node-2 on fabric A: promised 2026-12-14T01:00:00Z, accepted 2026-12-14T00:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | d-node-3 r1 | synthetic export | node-3 on fabric B: promised 2026-12-14T01:00:00Z, accepted 2026-12-14T00:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | d-node-4 r1 | synthetic export | node-4 on fabric A: promised 2026-12-14T01:00:00Z, not accepted |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-1-cooling r1 | synthetic export | node-1 cooling: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-1-network_path r1 | synthetic export | node-1 network path: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-1-power r1 | synthetic export | node-1 power: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-1-rack_space r1 | synthetic export | node-1 rack space: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-1-storage r1 | synthetic export | node-1 storage: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-2-cooling r1 | synthetic export | node-2 cooling: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-2-network_path r1 | synthetic export | node-2 network path: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-2-power r1 | synthetic export | node-2 power: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-2-rack_space r1 | synthetic export | node-2 rack space: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-2-storage r1 | synthetic export | node-2 storage: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-3-cooling r1 | synthetic export | node-3 cooling: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-3-network_path r1 | synthetic export | node-3 network path: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-3-power r1 | synthetic export | node-3 power: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-3-rack_space r1 | synthetic export | node-3 rack space: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-3-storage r1 | synthetic export | node-3 storage: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-4-cooling r1 | synthetic export | node-4 cooling: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-4-network_path r1 | synthetic export | node-4 network path: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-4-power r1 | synthetic export | node-4 power: not ready |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-4-rack_space r1 | synthetic export | node-4 rack space: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:00:00Z | 2026-12-14T00:00:00Z | r-node-4-storage r1 | synthetic export | node-4 storage: ready 2026-12-13T23:00:00Z |
| 2026-12-14T00:30:00Z | 2026-12-14T00:30:00Z | q-1 r1 | synthetic export | job-1 asks for 16 GPUs for 3 h from 2026-12-14T01:00:00Z |
| 2026-12-14T00:30:00Z | 2026-12-14T00:30:00Z | q-2 r1 | synthetic export | job-2 asks for 16 GPUs for 3 h from 2026-12-14T01:00:00Z |
| 2026-12-14T01:00:00Z | 2026-12-14T01:00:00Z | a-1 r1 | synthetic export | job-1-try-1 ran job-1 on node-1, node-2: running |
| 2026-12-14T01:00:00Z | 2026-12-14T01:00:00Z | o-1 r1 | synthetic export | option finish-power-work: deliver late node |
| 2026-12-14T01:00:00Z | 2026-12-14T01:00:00Z | o-2 r1 | synthetic export | option recable-node-3: move node to fabric |
| 2026-12-14T01:00:00Z | 2026-12-14T01:00:00Z | o-3 r1 | synthetic export | option rent-two-nodes: add capacity |
