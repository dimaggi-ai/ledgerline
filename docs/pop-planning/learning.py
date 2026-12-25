"""Supplementary checks computed strictly from the dated planning exports."""
from collections import defaultdict

MODELS = ("corrected", "last_request", "raw_por")


def serial(s):
    year, month = map(int, s.split("-"))
    return year * 12 + month


def replay(rows):
    """Frozen rolling rule. Only look at targets already settled at this origin."""
    groups = defaultdict(list)
    for r in rows:
        if serial(r["target_month"]) - serial(r["origin_month"]) != r["lag_months"]:
            raise ValueError("Origin does not match lag")
        groups[r["team"], r["lag_months"]].append(r)
    output = []
    for (team, lag), group in sorted(groups.items()):
        for r in group:
            if not r["target_month"].startswith("2026-"):
                continue
            now = serial(r["origin_month"])
            past = [x for x in group if 0 <= now - serial(x["target_month"]) < 12]
            months = len({x["target_month"] for x in past})
            def loss(k):
                return sum(abs(x[k + "_blocks"] - x["requested_blocks"]) for x in past)
            # Cold start and ties keep the incumbent. No future labels.
            chosen = min(MODELS, key=loss) if months == 12 else "corrected"
            output.append(dict(region=r["region"], metro=r["metro"], team=team, lag_months=lag,
                               origin_month=r["origin_month"], target_month=r["target_month"],
                               settled_months=months, train_rows=len(past), chosen=chosen,
                               **{m + "_blocks": r[m + "_blocks"] for m in MODELS},
                               challenger_blocks=r[chosen + "_blocks"],
                               requested_blocks=r["requested_blocks"], evidence_class="SIMULATED"))
    return output


def service(allocations, roadmap):
    """Roll up queues across sites, once per team per month, and flag event overlaps."""
    cells = defaultdict(lambda: defaultdict(int))
    for r in allocations:
        key = (r["scenario"], r["horizon_months"], r["region"], r["metro"], r["team"],
               r["month"], r["decision_id"], r["forecast_id"])
        for field in ("forecast_blocks", "served_blocks", "blocked_blocks",
                      "baseline_blocked_blocks", "blocked_cost_usd"):
            cells[key][field] += r[field]
    events = defaultdict(list)
    for e in roadmap:
        if e["included"] and e["blocks"] and e["milestone"] != "Existing service":
            events[e["scenario"], e["metro"], e["team"]].append(e)
    output = []
    for (s, h, region, metro, team, month, did, fid), row in sorted(cells.items()):
        if row["served_blocks"] + row["blocked_blocks"] != row["forecast_blocks"]:
            raise ValueError("Inconsistent allocation " + fid)
        active = [e["event_id"] for e in events[s, metro, team]
                  if e["start_month"] <= month <= e["end_month"]]
        output.append(dict(scenario=s, horizon_months=h, region=region, metro=metro, team=team,
                           month=month, decision_id=did, forecast_id=fid, **row,
                           review_event_ids="|".join(sorted(active)) if row["blocked_blocks"] else "",
                           evidence_class="SIMULATED"))
    return output


def decompose(decisions, monthly, risks):
    """Separate losses before commissioning from persistent gaps and deferrals."""
    out = []
    for d in decisions:
        key = d["decision_id"]
        cutoff = d["ready_month"]
        rows = [r for r in monthly if r["decision_id"] == key]
        gaps = [r for r in risks if r["decision_id"] == key]
        def blocked(xs):
            return sum(r["blocked_blocks"] for r in xs)
        early = blocked(r for r in rows if cutoff and r["month"] < cutoff)
        late = blocked(r for r in rows if cutoff and r["month"] >= cutoff)
        hold = 0 if cutoff else blocked(rows)
        if early + late + hold != d["blocked_block_months"] or blocked(gaps) != d["blocked_block_months"]:
            raise ValueError("Unreconciled service gap for " + key)
        end = max(x["month"] for x in rows)
        limits = [r["pop_id"]+"="+r["limiting_resource"] for r in rows
                  if r["month"] == end and (r["facility_kw"] or r["racks"])]
        out.append(dict(scenario=d["scenario"], horizon_months=d["horizon_months"],
                        region=d["region"], metro=d["metro"], decision_id=key,
                        ready_month=cutoff, before_ready=early, from_ready=late, hold=hold,
                        evals=blocked(g for g in gaps if g["team"]=="Evals"),
                        milestone_team_months=sum(bool(g["review_event_ids"]) for g in gaps),
                        end_limits=" / ".join(limits) or "No installed site",
                        evidence_class="SIMULATED"))
    return out
