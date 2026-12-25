"""Strict table, unit, identity, vintage and reconciliation checks."""

import csv
from io import StringIO
import re

from . import AS_OF, EVIDENCE, FUTURE, HISTORY, LAGS, REGIONS, RESOURCES, SCENARIOS, TEAMS, month

FIELDS = {
    "sites": ("region metro pop_id status " + " ".join(RESOURCES) +
              " peak_pue_milli reserve_pct scale_up_domain scale_up_gbps_per_accelerator"
              " scale_out_gbps_per_accelerator oversubscription_x100 max_fabric_accelerators"
              " topology congestion_control failure_domain qualification"),
    "options": ("option_id pop_id kind lead_months capex_usd monthly_opex_usd " +
                " ".join("add_" + k for k in RESOURCES)),
    "teams": "team blocked_usd_per_block_month",
    "block": ("racks space_m2 it_kw wan_gbps accelerators checkpoint_gbps scale_up_domain"
              " min_scale_up_gbps_per_accelerator min_scale_out_gbps_per_accelerator"
              " max_oversubscription_x100 goodput_pct"),
    "roadmap": ("scenario region metro team event_id milestone start_month end_month blocks"
                " included confidence"),
    "history": "metro team month por_blocks requested_blocks consumed_blocks unserved_blocks",
    "archive": "metro team target_month origin_month lag_months por_blocks",
}
TEXT = set(("region metro pop_id status topology congestion_control failure_domain qualification "
            "option_id kind team scenario event_id milestone start_month end_month confidence "
            "month target_month origin_month as_of evidence_class").split())


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def parse(name: str, content: bytes) -> list[dict]:
    reader = csv.DictReader(StringIO(content.decode("utf-8-sig")), strict=True)
    fields = FIELDS[name].split() + ["as_of", "evidence_class"]
    _check(sorted(reader.fieldnames or []) == sorted(fields), f"{name}: bad or duplicate headers")
    rows = []
    for n, r in enumerate(reader, 2):
        where = f"{name}.csv row {n}"
        _check(None not in r, f"{where}: extra column")
        for key, value in r.items():
            if key in TEXT:
                # Keep names and exported IDs printable and spreadsheet-safe.
                pattern = r"[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,119}"
                _check(value and value == value.strip() and re.fullmatch(pattern, value),
                       f"{where}: invalid or missing {key}")
            else:
                _check(value and re.fullmatch(r"[0-9]{1,12}", value),
                       f"{where}: expected a nonnegative integer for {key}")
                r[key] = int(value)
        _check(r["as_of"] == AS_OF and r["evidence_class"] == EVIDENCE,
               f"{where}: expected {AS_OF} {EVIDENCE}")
        rows.append(r)
    _check(rows, f"{name}: empty table")
    return rows


def _unique(rows, *keys):
    index = {}
    for r in rows:
        key = tuple(r[k] for k in keys)
        _check(key not in index, f"duplicate {keys}: {key}")
        index[key] = r
    return index


def validate(data: dict[str, list[dict]]) -> None:
    _check(len(data["block"]) == 1, "expected one block specification")
    b = data["block"][0]
    _check(all(b[k] > 0 for k in FIELDS["block"].split()) and b["goodput_pct"] <= 100
           and b["max_oversubscription_x100"] >= 100
           and b["accelerators"] % b["scale_up_domain"] == 0, "invalid block specification")
    _check(set(_unique(data["teams"], "team")) == {(t,) for t in TEAMS}, "missing or unknown team")

    sites = _unique(data["sites"], "pop_id")
    regions = {}
    for s in sites.values():
        _check(s["region"] in REGIONS and regions.setdefault(s["metro"], s["region"]) == s["region"],
               f"invalid region for {s['metro']}")
        _check(s["status"] in ("active", "prospective"), "invalid site status")
        _check(s["status"] == "active" or not any(s[k] for k in RESOURCES),
               "prospective POP cannot have installed resources")
        _check(s["qualification"] in ("passed", "failed", "unverified"), "invalid qualification")
        _check(s["peak_pue_milli"] >= 1000 and s["reserve_pct"] <= 100
               and s["oversubscription_x100"] >= 100, "invalid PUE, reserve or oversubscription")
    _unique(data["options"], "option_id")
    allowed = {"network": {"wan_gbps", "checkpoint_gbps"}, "power": {"facility_kw"},
               "fit_out": set(RESOURCES), "new_pop": set(RESOURCES)}
    for o in data["options"]:
        site = sites.get((o["pop_id"],))
        kind = o["kind"]
        _check(site and kind in allowed and o["option_id"] != "no_buy", "invalid option or target")
        _check(1 <= o["lead_months"] <= 120, "lead_months must be 1 to 120")
        add = {k for k in RESOURCES if o["add_" + k]}
        _check(add and add <= allowed[kind], "incompatible or empty resource increment")
        _check((site["status"] == "prospective") == (kind == "new_pop")
               and (kind != "new_pop" or add == set(RESOURCES)), "incomplete or misplaced new POP")

    _unique(data["roadmap"], "event_id")
    coverage = set()
    last_event = {}
    # In start order, each inclusive range must begin after its predecessor ends.
    for e in sorted(data["roadmap"], key=lambda row: (row["start_month"], row["event_id"])):
        _check(regions.get(e["metro"]) == e["region"], "roadmap geography mismatch")
        _check(e["start_month"] in FUTURE and e["end_month"] in FUTURE
               and e["start_month"] <= e["end_month"], "invalid roadmap date range")
        _check(e["included"] in (0, 1) and e["confidence"] in ("low", "medium", "high"),
               "invalid inclusion or confidence")
        group = (e["scenario"], e["metro"], e["team"])
        coverage.add(group)
        milestone = re.sub(r"[\s._-]+", " ", e["milestone"].casefold()).strip()
        previous = last_event.get((group, milestone))
        if previous and e["start_month"] <= previous["end_month"]:
            raise ValueError(f"overlapping roadmap milestone: {previous['event_id']} and {e['event_id']}")
        last_event[group, milestone] = e
    _check(coverage == {(s, m, t) for s in SCENARIOS for m in regions for t in TEAMS},
           "missing or unknown roadmap scenario, metro or team")

    history = _unique(data["history"], "metro", "team", "month")
    archive = _unique(data["archive"], "metro", "team", "target_month", "lag_months")
    expected = {(m, t, d) for m in regions for t in TEAMS for d in HISTORY}
    _check(set(history) == expected, "missing or unknown history row")
    _check(set(archive) == {(*key, lag) for key in expected for lag in LAGS},
           "missing or unknown archived forecast")
    for key, h in history.items():
        _check(h["consumed_blocks"] + h["unserved_blocks"] == h["requested_blocks"],
               f"requests do not reconcile for {key}")
        _check(archive[(*key, 1)]["por_blocks"] == h["por_blocks"],
               f"one-month PoR disagrees with history for {key}")
        for lag in LAGS:
            a = archive[(*key, lag)]
            i = HISTORY.index(a["target_month"]) - len(HISTORY)
            _check(a["origin_month"] == month(i - lag), f"invalid archive vintage for {key}")
