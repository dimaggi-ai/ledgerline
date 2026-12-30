"""Enumerate one optional project and its order date in each independent metro."""

from collections import defaultdict

from . import EVIDENCE, FUTURE, HORIZONS, RESOURCES, SCENARIOS, month
from .physical import envelope


def _loss(demand, capacity, weights):
    """A slot cannot cross a POP. Only whole, already qualified slots enter here."""
    blocked = cost = 0
    for team, weight in weights.items():
        used = min(capacity, demand[team]["forecast_blocks"])
        shortage = demand[team]["forecast_blocks"] - used
        capacity -= used
        blocked += shortage
        cost += shortage * weight
    return blocked, cost


def _place(demand, sites, weights):
    """Route whole blocks within a metro. Attribute unmet traffic to the first queue."""
    remaining = {pop: env["capacity_blocks"] for pop, env in sites.items()}
    placed = {}
    for team in weights:
        need = demand[team]["forecast_blocks"]
        for pop in sites:
            accepted = min(need, remaining[pop])
            placed[pop, team] = [accepted, 0]
            need -= accepted
            remaining[pop] -= accepted
        placed[next(iter(sites)), team][1] = need
    return placed


def _candidates(key, demands, base, alternatives, weights):
    horizon = len(demands)
    base_capacity = sum(site["capacity_blocks"] for site in base.values())
    initial = [_loss(d, base_capacity, weights) for d in demands]
    first = next((i for i, (blocked, _) in enumerate(initial) if blocked), None)
    before = sum(b for b, _ in initial)
    no_buy = sum(c for _, c in initial)

    def case(module, start, ready, capacity, losses):
        add = capacity - base_capacity
        blocked = sum(b for b, _ in losses)
        blocked_cost = sum(c for _, c in losses)
        lead = module["lead_months"]
        capex = module["capex_usd"]
        opex = module["monthly_opex_usd"] * (horizon - ready)
        total = capex + opex + blocked_cost
        recovered = before - blocked
        buy = start is not None
        latest = first - lead if first is not None and buy else None
        return dict(
            **key, option_id=module["option_id"], kind=module["kind"], pop_id=module["pop_id"],
            order_month=month(start) if buy else "", ready_month=month(ready) if buy else "",
            lead_months=lead, first_gap_month=month(first) if first is not None else "",
            latest_start_month=month(latest) if latest is not None else "",
            late_months=max(0, start - latest) if latest is not None else 0,
            baseline_capacity_blocks=base_capacity, post_capacity_blocks=capacity,
            added_capacity_blocks=add, baseline_blocked_block_months=before,
            blocked_block_months=blocked, recovered_block_months=recovered,
            added_idle_block_months=add * (horizon - ready) - recovered,
            capex_usd=capex, monthly_opex_usd=module["monthly_opex_usd"], opex_usd=opex,
            blocked_cost_usd=blocked_cost, total_cost_usd=total, no_buy_cost_usd=no_buy,
            savings_usd=no_buy - total, break_even_capex_usd=no_buy - blocked_cost - opex,
            evidence_class=EVIDENCE)

    noop = dict(option_id="no_buy", kind="no_buy", pop_id="", lead_months=0,
                capex_usd=0, monthly_opex_usd=0)
    yield case(noop, None, horizon, base_capacity, initial)
    for option, new in alternatives:
        lead = option["lead_months"]
        capacity = base_capacity - base[option["pop_id"]]["capacity_blocks"] + new["capacity_blocks"]
        after = [_loss(d, capacity, weights) for d in demands]
        for start in range(horizon - lead):
            ready = start + lead
            yield case(option, start, ready, capacity, initial[:ready] + after[ready:])


def _materials(choice, option):
    # Counts are exact units delivered together. Costs belong to the bundle once.
    units = {"racks": ("rack", 1), "space_m2": ("white_space_m2", 1),
             "facility_kw": ("power_module_kw", 200), "cooling_kw": ("cooling_module_kw", 144),
             "wan_gbps": ("wan_link_gbps", 100), "checkpoint_gbps": ("checkpoint_link_gbps", 320),
             "fabric_slots": ("fabric_cell", 1)}
    for res in RESOURCES:
        amount = option["add_" + res]
        if amount:
            label, size = units[res]
            if amount % size:
                size = amount  # custom size supplied by the input
            fields = ("decision_id", "scenario", "horizon_months", "region", "metro", "pop_id",
                      "option_id", "order_month", "ready_month", "lead_months")
            yield {**{f: choice[f] for f in fields}, "resource": res, "item": label,
                   "quantity": amount // size, "unit_size": size, "total_increment": amount,
                   "evidence_class": EVIDENCE}


def _schedule(out, key, choice, demands, base, upgrade, weights, spec):
    for month_key, demand in zip(FUTURE, demands):
        ready = choice["ready_month"] and month_key >= choice["ready_month"]
        sites = dict(base)
        if ready:
            sites[choice["pop_id"]] = upgrade
        before = _place(demand, base, weights)
        placed = _place(demand, sites, weights)
        for pop, site in sites.items():
            point = dict(**key, month=month_key, pop_id=pop, option_id=choice["option_id"],
                         project_ready=int(bool(ready) and pop == choice["pop_id"]))
            served = blocked = base_served = base_blocked = 0
            for team, weight in weights.items():
                s, b = placed[pop, team]
                s0, b0 = before[pop, team]
                served += s
                blocked += b
                base_served += s0
                base_blocked += b0
                out["allocations"].append(dict(
                    **point, team=team, forecast_id=demand[team]["forecast_id"],
                    forecast_blocks=s + b, served_blocks=s, blocked_blocks=b,
                    blocked_cost_usd=b * weight, baseline_served_blocks=s0,
                    baseline_blocked_blocks=b0, evidence_class=EVIDENCE))
            required = served + blocked
            out["monthly"].append(dict(
                **point, forecast_blocks=required, required_racks=required * spec["racks"],
                required_m2=required * spec["space_m2"], required_it_kw=required * spec["it_kw"],
                required_wan_gbps=required * spec["wan_gbps"],
                required_checkpoint_gbps=required * spec["checkpoint_gbps"],
                **site, served_blocks=served, blocked_blocks=blocked,
                idle_blocks=site["capacity_blocks"] - served,
                useful_service_blocks=served * spec["goodput_pct"] / 100,
                baseline_capacity_blocks=base[pop]["capacity_blocks"],
                baseline_served_blocks=base_served, baseline_blocked_blocks=base_blocked,
                baseline_limiting_resource=base[pop]["limiting_resource"],
                **{"baseline_" + field: base[pop][field] for field in (*RESOURCES, "usable_it_kw")},
                evidence_class=EVIDENCE))


def plan(data: dict[str, list[dict]], forecast: list[dict]) -> dict[str, list[dict]]:
    out = {k: [] for k in ("monthly", "allocations", "decisions", "candidates", "materials")}
    spec = data["block"][0]
    weights = {r["team"]: r["blocked_usd_per_block_month"] for r in
               sorted(data["teams"], key=lambda x: (-x["blocked_usd_per_block_month"], x["team"]))}
    signals = defaultdict(dict)
    for row in forecast:
        signals[row["scenario"], row["metro"], row["month"]][row["team"]] = row
    regions = {s["metro"]: s["region"] for s in data["sites"]}
    for metro, region in sorted(regions.items()):
        sites = {s["pop_id"]: s for s in sorted(data["sites"], key=lambda x: (x["status"], x["pop_id"]))
                 if s["metro"] == metro}
        base = {pop: envelope(site, spec) for pop, site in sites.items()}
        alternatives = [(o, envelope(sites[o["pop_id"]], spec, o))
                        for o in sorted(data["options"], key=lambda x: x["option_id"])
                        if o["pop_id"] in sites]
        for scenario in SCENARIOS:
            for horizon in HORIZONS:
                key = dict(horizon_months=horizon, scenario=scenario, region=region, metro=metro,
                           decision_id=f"D-{scenario}-{metro}-{horizon}")
                demands = [signals[scenario, metro, m] for m in FUTURE[:horizon]]
                cases = list(_candidates(key, demands, base, alternatives, weights))
                # Equal total cost favours no purchase, then lower capital and later order.
                best = min(cases, key=lambda c: (c["total_cost_usd"], c["kind"] != "no_buy",
                                                 c["capex_usd"], -FUTURE.index(c["order_month"])
                                                 if c["order_month"] else 0, c["option_id"]))
                for c in cases:
                    c["selected"] = int(c is best)
                out["decisions"].append(best)
                out["candidates"].extend(cases)
                upgrade = None
                for option, new in alternatives:
                    if option["option_id"] == best["option_id"]:
                        out["materials"].extend(_materials(best, option))
                        upgrade = new
                _schedule(out, key, best, demands, base, upgrade, weights, spec)
    return out
