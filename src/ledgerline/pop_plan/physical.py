"""Integer POP envelopes. Each slot is one independent, single-site fabric."""

from . import RESOURCES

if __package__ == "pop_plan":  # Standalone, standard-library invocation
    from fabric import validate_fabric_qualification_profile, FABRIC_QUALIFICATION_SCHEMA
else:
    from ..fabric import validate_fabric_qualification_profile, FABRIC_QUALIFICATION_SCHEMA


def design_profile(site: dict, block: dict) -> dict:
    """The site's fabric with the block design's checkpoint requirement. Each number names its own source."""
    up = {"domain_size": site["scale_up_domain"],
          "bandwidth_gbps_per_accelerator_unidirectional": site["scale_up_gbps_per_accelerator"]}
    out = {"bandwidth_gbps_per_accelerator": site["scale_out_gbps_per_accelerator"],
           "oversubscription": site["oversubscription_x100"] / 100,
           "max_accelerators_per_fabric": site["max_fabric_accelerators"]}
    provenance = {f"{part}.{key}": {"source": site["pop_id"], "as_of": site["as_of"] + "-01"}
                  for part, values in (("scale_up", up), ("scale_out", out)) for key in values}
    # Per-accelerator design minimum. Actual delivered checkpoint bandwidth
    # is separately enforced as a shared POP ceiling in envelope().
    needed = block["checkpoint_gbps"] / block["accelerators"]
    provenance["storage.checkpoint_bandwidth_gbps_per_accelerator"] = {
        "source": "block design: checkpoint_gbps / accelerators, a requirement and not a site reading",
        "as_of": block["as_of"] + "-01", "basis": block["evidence_class"], "value": needed}
    return dict(schema=FABRIC_QUALIFICATION_SCHEMA, kind="profile", id=site["pop_id"],
                scale_up=up, scale_out=out, provenance=provenance,
                failure_domains=[site["failure_domain"]],
                storage={"checkpoint_bandwidth_gbps_per_accelerator": needed})


def fabric_gates(site: dict, block: dict) -> list[str]:
    """A prospect is evaluated against its design, never credited installed slots."""
    checks = {
        "fabric_profile": not validate_fabric_qualification_profile(design_profile(site, block)),
        "qualification": site["qualification"] == "passed",
        "scale_up": (site["scale_up_domain"] == block["scale_up_domain"]
                     and site["scale_up_gbps_per_accelerator"] >= block["min_scale_up_gbps_per_accelerator"]),
        "scale_out": (site["scale_out_gbps_per_accelerator"] * 100 >=
                      block["min_scale_out_gbps_per_accelerator"] * site["oversubscription_x100"]),
        "oversubscription": site["oversubscription_x100"] <= block["max_oversubscription_x100"],
        "fabric_size": site["max_fabric_accelerators"] >= block["accelerators"],
        "topology": site["topology"] == "leaf-spine",
        "congestion_control": site["congestion_control"] == "ECN",
    }
    return [name for name, passed in checks.items() if not passed]


def envelope(site: dict, block: dict, module: dict | None = None) -> dict:
    r = {name: site[name] + (module["add_" + name] if module else 0) for name in RESOURCES}
    pue = site["peak_pue_milli"]
    it = r["facility_kw"] * 1000 * (100 - site["reserve_pct"]) // (100 * pue)
    gates = fabric_gates(site, block)
    limits = dict(racks=r["racks"] // block["racks"], space=r["space_m2"] // block["space_m2"],
                  power=it // block["it_kw"], cooling=r["cooling_kw"] // block["it_kw"],
                  wan=r["wan_gbps"] // block["wan_gbps"],
                  checkpoint=r["checkpoint_gbps"] // block["checkpoint_gbps"],
                  fabric=r["fabric_slots"] if not gates else 0)
    capacity = min(limits.values())
    return dict(**r, peak_pue_milli=pue, reserve_pct=site["reserve_pct"], usable_it_kw=it,
                **{f"{k}_limit_blocks": v for k, v in limits.items()},
                fabric_gates_failed="|".join(gates),
                limiting_resource="|".join(k for k, v in limits.items() if v == capacity),
                capacity_blocks=capacity, stranded_rack_blocks=limits["racks"] - capacity,
                raw_accelerators=r["fabric_slots"] * block["accelerators"],
                qualified_accelerators=capacity * block["accelerators"],
                useful_capacity_blocks=capacity * block["goodput_pct"] / 100)
