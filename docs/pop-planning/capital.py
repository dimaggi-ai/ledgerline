"""Independent analysis of complete monthly options. Integer currency, no execution."""
from collections import defaultdict
from itertools import groupby


def solve(rows, limit, loss_pct=100):
    """Exact multiple-choice capital frontier. Limit in USD. Loss weight in percent."""
    if type(limit) is not int or limit < 0 or type(loss_pct) is not int or loss_pct < 0:
        raise ValueError("Expected a nonnegative whole-dollar budget and whole penalty percent")
    def cost(c):
        return 100 * (c["capex_usd"] + c["opex_usd"]) + loss_pct * c["blocked_cost_usd"]
    states = [(0, 0, [])]
    if not rows or len({(x['scenario'], x['horizon_months']) for x in rows}) != 1:
        raise ValueError("One nonempty horizon and scenario required")
    for metro, group in groupby(sorted(rows, key=lambda r:r["metro"]), key=lambda r:r["metro"]):
        best = {}
        has_wait = False
        for row in group:
            spend = row["capex_usd"]
            if any(type(x) is not int or x < 0 for x in (spend, row['blocked_cost_usd'], row['opex_usd'])):
                raise ValueError("Costs must be nonnegative whole dollars")
            if row["kind"] == "no_buy":
                if spend or row["opex_usd"] or has_wait:
                    raise ValueError("Expected a single zero-capital, zero-opex wait option")
                has_wait = True
            def priority(x):
                month = int(x["order_month"].replace("-", "") or "0")
                return cost(x), x["kind"] != "no_buy", -month, x["option_id"]
            if spend not in best or priority(row) < priority(best[spend]):
                best[spend] = row
        if not has_wait:
            raise ValueError("Missing wait alternative for " + metro)
        trial = {}
        for used, objective, taken in states:
            for extra, row in best.items():
                s = used + extra
                if s > limit:
                    continue
                t = objective + cost(row)
                if s not in trial or t < trial[s][0]:
                    trial[s] = (t, taken + [row])
        states = []
        for s,(t,plan) in sorted(trial.items()):
            if not states or t < states[-1][1]:
                states.append((s, t, plan))
    return states


def frontier(rows):
    result = []
    for (scenario,h), group in groupby(sorted(rows, key=lambda r:(r['scenario'],r['horizon_months'])),
                                      key=lambda r:(r['scenario'],r['horizon_months'])):
        items = list(group)
        limit = sum(r['capex_usd'] for r in items)
        for cap, cents, selected in solve(items,limit):
            result.append(dict(scenario=scenario,horizon_months=h,capex_usd=cap,
                               opex_usd=sum(r['opex_usd'] for r in selected),
                               blocked_cost_usd=sum(r['blocked_cost_usd'] for r in selected),
                               total_cost_usd=cents//100,
                               blocked_block_months=sum(r['blocked_block_months'] for r in selected),
                               orders=' | '.join(r['option_id']+' @ '+r['order_month']
                                                 for r in selected if r['kind']!='no_buy') or 'no_buy',
                               evidence_class='SIMULATED'))
    return result


def regret(rows):
    """One common action/date per metro. No scenario probabilities or budget constraint."""
    clusters = defaultdict(list)
    for r in rows:
        clusters[(r["horizon_months"], r["region"], r["metro"])].append(r)
    out = []
    plans = ("T9","T12","T15")
    for (h,region,metro),group in sorted(clusters.items()):
        opt = {p:min(x["total_cost_usd"] for x in group if x["scenario"]==p) for p in plans}
        actions = defaultdict(dict)
        for x in group:
            key = x["option_id"],x["order_month"]
            if x["scenario"] in actions[key]:
                raise ValueError("Duplicate alternative")
            actions[key][x["scenario"]] = x
        eligible=[]
        for key,d in actions.items():
            if set(d)!=set(plans):
                continue
            v={p:d[p]["total_cost_usd"]-opt[p] for p in plans}
            eligible.append((max(v.values()), d["T12"]["capex_usd"],sum(v.values()),key, v))
        if not eligible:
            raise ValueError("No comparable purchase alternative")
        worst,cap,_,(oid,dt),v=min(eligible)
        out.append(dict(horizon_months=h,region=region,metro=metro,option_id=oid,order_month=dt,
                        capex_usd=cap,worst_regret_usd=worst,
                        **{p+"_regret_usd":v[p] for p in plans},evidence_class="SIMULATED"))
    return out
