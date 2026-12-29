"""Synthetic fixture. The generator is separate from the forecasting engine."""

from . import AS_OF, EVIDENCE, HISTORY, LAGS, RESOURCES, TEAMS, month

# Starting run-rate per team in TEAMS order, then release programme start index.
MARKETS = {
    "IAD": ("NASA", (8, 9, 2), 2),
    "GRU": ("NASA", (4, 6, 1), 13),
    "LHR": ("EMEA", (4, 4, 1), 8),
    "FRA": ("EMEA", (5, 6, 2), 18),
    "SIN": ("APAC", (4, 5, 1), 11),
    "NRT": ("APAC", (4, 5, 2), 16),
    "SYD": ("APAC", (0, 0, 0), 20),
}


def _tag(**row):
    return dict(**row, as_of=AS_OF, evidence_class=EVIDENCE)


def _sites():
    # Independent resource ceilings expressed here as equivalents for readability.
    for pop, ceilings in (
        ("IAD1", (30, 32, 31, 31, 11, 32, 30)),
        ("IAD2", (11, 12, 11, 12, 11, 13, 10)),
        ("IAD3", (0,) * 7),
        ("GRU1", (25, 26, 12, 24, 26, 26, 25)),
        ("LHR1", (11, 10, 23, 23, 24, 24, 23)),
        ("FRA1", (13, 14, 14, 14, 13, 14, 12)),
        ("FRA2", (13, 13, 12, 13, 13, 13, 13)),
        ("SIN1", (26, 28, 26, 26, 27, 17, 27)),
        ("NRT1", (24, 25, 26, 11, 25, 26, 26)),
        ("SYD1", (0,) * 7),
    ):
        resources = dict(zip(RESOURCES, (n * size for n, size in
                             zip(ceilings, (2, 12, 200, 144, 100, 320, 1)))))
        metro = pop[:3]
        yield _tag(region=MARKETS[metro][0], metro=metro, pop_id=pop,
                   status="active" if any(ceilings) else "prospective", **resources,
                   peak_pue_milli=1250, reserve_pct=10, scale_up_domain=8,
                   scale_up_gbps_per_accelerator=3600, scale_out_gbps_per_accelerator=400,
                   oversubscription_x100=125, max_fabric_accelerators=128,
                   topology="leaf-spine", congestion_control="ECN", failure_domain=pop,
                   qualification="passed")


def _options():
    def module(pop, kind, lead, capex, opex, **increments):
        adds = {"add_" + k: increments.get(k, 0) for k in RESOURCES}
        return _tag(option_id=pop + "-" + kind, pop_id=pop, kind=kind,
                    lead_months=lead, capex_usd=capex, monthly_opex_usd=opex, **adds)

    yield module("IAD1", "network", 6, 2_600_000, 35_000, wan_gbps=1600)
    yield module("IAD1", "power", 12, 4_200_000, 20_000, facility_kw=1600)
    yield module("GRU1", "power", 12, 5_600_000, 28_000, facility_kw=2400)
    yield module("GRU1", "network", 5, 950_000, 18_000, wan_gbps=800)
    yield module("LHR1", "fit_out", 10, 4_200_000, 48_000, racks=24, space_m2=144)
    yield module("FRA2", "power", 9, 2_300_000, 16_000, facility_kw=800)
    yield module("SIN1", "network", 7, 1_600_000, 20_000, checkpoint_gbps=2880)
    yield module("NRT1", "fit_out", 10, 3_000_000, 24_000, cooling_kw=1728)
    for pop, lead, cost in (("IAD3", 22, 24_000_000), ("SYD1", 18, 23_000_000)):
        yield module(pop, "new_pop", lead, cost, 120_000, racks=24, space_m2=144,
                     facility_kw=2400, cooling_kw=1728, wan_gbps=1200,
                     checkpoint_gbps=3840, fabric_slots=12)


def _roadmap():
    # T labels are example revisions at one cutoff, without probabilities.
    for scenario, delay, change in (("T9", 4, -1), ("T12", 0, 0), ("T15", -2, 2)):
        for metro, (region, base, release) in MARKETS.items():
            def event(team, key, label, start, end, blocks, confidence="high", include=1):
                return _tag(scenario=scenario, region=region, metro=metro, team=team,
                            event_id=f"{scenario}-{metro}-{key}", milestone=label,
                            start_month=month(start), end_month=month(end), blocks=blocks,
                            included=include, confidence=confidence)

            for team, units in zip(TEAMS, base):
                if units:
                    yield event(team, team, "Existing service", 0, 59, units)
            t = release + delay
            yield event("Research", "train", "Model training", t, t + 7, 3 + change)
            yield event("Evals", "test", "Release evaluation", t + 6, t + 9, 3 + change)
            launch = 8 if metro == "SYD" else 5
            yield event("Product", "launch", "Regional launch", t + 9, 59, launch + change)
            yield event("Research", "tune", "Second training run", t + 18, t + 26,
                        4 + change, "medium")
            yield event("Evals", "retest", "Regression evaluation", t + 24, t + 28,
                        2 + change, "medium")
            yield event("Product", "expand", "Serving expansion", t + 27, 59,
                        3 + change, "medium")
            yield event("Research", "idea", "Unapproved experiment", t + 30, t + 34,
                        4, "low", 0)
            yield event("Product", "renew", "Next rollout", t + 35, 59,
                        2 + change, "medium")


def _signals():
    history, archive = [], []
    for idx, (metro, (_, base, _)) in enumerate(MARKETS.items()):
        for j, (team, level) in enumerate(zip(TEAMS, base)):
            for t, target in enumerate(HISTORY):
                # Scheduled expansion is public to both processes. Generate the
                # archived plans from the schedule, never from future requests.
                pace = (55 + t) * level
                for lag in LAGS:
                    revision = ((t - lag + idx + j) % 9 == 1) * int(level > 0)
                    plan = (pace + 50) // 100 + revision
                    archive.append(_tag(metro=metro, team=team, target_month=target,
                                        origin_month=month(t - 48 - lag), lag_months=lag,
                                        por_blocks=plan))
                burst = int((3 * t + idx + j) % 11 < 2)
                trend = (85, 121, 100)[j]
                requests = (pace * trend + 5000) // 10000 + (burst if level else 0)
                served = max(0, requests - int((t + j + idx) % 5 == 0))
                history.append(_tag(metro=metro, team=team, month=target,
                                    por_blocks=archive[-len(LAGS)]["por_blocks"],
                                    requested_blocks=requests, consumed_blocks=served,
                                    unserved_blocks=requests - served))
    return history, archive


def tables() -> dict[str, list[dict]]:
    history, archive = _signals()
    spec = _tag(racks=2, space_m2=12, it_kw=144, wan_gbps=100, accelerators=64,
                checkpoint_gbps=320, scale_up_domain=8, min_scale_up_gbps_per_accelerator=3200,
                min_scale_out_gbps_per_accelerator=200, max_oversubscription_x100=150,
                goodput_pct=80)
    teams = [_tag(team=t, blocked_usd_per_block_month=c)
             for t, c in zip(TEAMS, (75_000, 130_000, 45_000))]
    return {"sites": list(_sites()), "options": list(_options()), "teams": teams,
            "block": [spec], "roadmap": list(_roadmap()),
            "history": history, "archive": archive}
