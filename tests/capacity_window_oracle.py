"""An independent answer key for the Capacity Window tests.

Nothing here imports the package. It solves the same small problems by brute force: list every plan
that treats indistinguishable futures alike, price each one, and keep the cheapest. It is slow and
simple on purpose.
"""

from __future__ import annotations

from fractions import Fraction as F
from itertools import product
from math import ceil, floor


def option_tree(futures, terms, expiry, lead, need, spot_week):
    """Cheapest expected cost of each starting action.

    ``futures`` is a list of dicts: p, needed, spot_ok, option_ready, firm_ready and seen, where seen
    is a list of (week, name, value).
    """
    weeks = range(0, min(expiry, need - lead) + 1)

    def bill(f, block_ready, ask):
        """Chance-weighted cost of one future from the spot week on."""
        cash, served = F(0), block_ready
        if ask and f["spot_ok"]:
            cash, served = F(terms["spot"]), True
        return f["p"] * (cash + (F(terms["loss"]) if f["needed"] and not served else 0))

    rows = []  # what each future shows week by week, and its bill without the block, with the right used, and with a firm block
    for f in futures:
        shows = {w: tuple((n, v) for at, n, v in f["seen"] if at <= w) for w in {*weeks, spot_week}}
        ready = {"none": False, "option": f["option_ready"], "firm": f["firm_ready"]}
        rows.append((f["p"], shows, {held: [bill(f, there, ask) for ask in (False, True)] for held, there in ready.items()}))

    def spot_stage(group, held):
        """Futures that look alike in the spot week must get the same answer: ask for spot, or don't."""
        totals = {}
        for _, shows, bills in group:
            slot = totals.setdefault(shows[spot_week], [F(0), F(0)])
            for ask in (0, 1):
                slot[ask] += bills[held][ask]
        return sum((min(t) for t in totals.values()), F(0))

    # The same knowledge can last for weeks. Using the right costs the same in any of them, so one
    # yes or no for each distinct thing the planner can know covers every plan.
    distinct = sorted({shows[w] for _, shows, _ in rows for w in weeks}, key=repr)
    reserve = None
    for choice in product((False, True), repeat=len(distinct)):
        plan = dict(zip(distinct, choice))
        used, kept = [], []
        for row in rows:
            (used if any(plan[row[1][w]] for w in weeks) else kept).append(row)
        cost = terms["premium"] + sum((p for p, _, _ in used), F(0)) * terms["strike"] + spot_stage(used, "option") + spot_stage(kept, "none")
        reserve = cost if reserve is None else min(reserve, cost)
    return {
        "firm": terms["firm"] + spot_stage(rows, "firm"),
        "reserve": reserve,
        "wait": spot_stage(rows, "none"),
        "decline": sum((f["p"] * terms["loss"] for f in futures if f["needed"]), F(0)),
    }


def physical(serving, job, islands, limit_kw, pue, kw, vcpu_free, write_free, late_hours, hours, other_kw=0, reserve_kw=0):
    """Try every way to place protected serving, then see whether the job still fits anywhere.

    ``islands`` is a list of (size, offered, right_fabric). Serving goes to installed islands first.
    """
    limit = floor(max(F(0), (F(limit_kw) - reserve_kw) / F(pue) - other_kw) / F(kw))
    installed = [i for i, (_, offered, _) in enumerate(islands) if not offered]
    room = sum(islands[i][0] for i in installed)
    inside = min(serving, room)
    spill = serving - inside

    def leftovers(indices, amount):
        """Largest hole each island can keep when ``amount`` is packed into the others first."""
        holes = {}
        for target in indices:
            others = sum(islands[i][0] for i in indices if i != target)
            holes[target] = islands[target][0] - max(0, amount - others)
        return holes

    offered = [i for i in range(len(islands)) if i not in installed]
    holes = {**leftovers(installed, inside), **leftovers(offered, spill)}
    support = job["devices"] * job["vcpu"] <= vcpu_free and F(job["gb"], job["flush"]) <= F(write_free)
    powered = serving + job["devices"] <= limit
    fits = [i for i, hole in holes.items() if islands[i][2] and hole >= job["devices"] and (not islands[i][1] or late_hours <= 0)]
    admitted = bool(fits) and support and powered
    present = room + (sum(islands[i][0] for i in offered) if late_hours <= 0 else 0)  # a late block serves nobody
    served = min(serving, limit, present)
    active = served + (job["devices"] if admitted else 0)
    return {
        "admitted": admitted,
        "power_limit": limit,
        "unserved": 0 if admitted else job["devices"] * hours,
        "serving_short": serving - served,
        "mwh": (other_kw + active * F(kw)) * F(pue) * hours / 1000,
    }


def devices(rps, prompt, output, prefill_rate, decode_rate):
    return ceil(F(rps) * F(prompt) / F(prefill_rate)), ceil(F(rps) * F(output) / F(decode_rate))
