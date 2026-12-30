"""Offline monthly POP planning on synthetic, integer units of service."""

from datetime import date

AS_OF = "2026-12"
EVIDENCE = "SIMULATED"
SCENARIOS = ("T9", "T12", "T15")
HORIZONS = (36, 60)
TEAMS = ("Research", "Product", "Evals")
REGIONS = ("NASA", "EMEA", "APAC")
LAGS = (1, 3, 6, 12)
RESOURCES = ("racks", "space_m2", "facility_kw", "cooling_kw", "wan_gbps",
             "checkpoint_gbps", "fabric_slots")


def month(index: int) -> str:
    """Index 0 is January 2027. Negative indices denote earlier months."""
    year, offset = divmod(index, 12)
    return date(2027 + year, offset + 1, 1).isoformat()[:7]


HISTORY = tuple(month(i) for i in range(-48, 0))
FUTURE = tuple(month(i) for i in range(max(HORIZONS)))
