"""Project 2026 statewide SBE precinct votes onto modern district plans."""

from __future__ import annotations

import json
import csv
import re
from collections import defaultdict
from datetime import datetime, timezone

from build_md_2000s_sbe_aggregates import aggregate, load_vote_rows
from build_md_2022_sbe_aggregates import DATA, PLANS, load_bef_crosswalk, merge_manifest
from build_md_2008_sbe_president_proxy import COUNTY_FIPS, norm_code, norm_name, resolve_vtd
from build_md_county_precinct_contests import ticket_nominee


ELECTION_DATE = "20261103"
CONTESTS = {
    "governor": "Governor",
    "comptroller": "Comptroller",
    "attorney_general": "Attorney General",
}
PLANS_2026 = {
    "congressional_2022_enacted": 8,
    "congressional_2021_mcrc": 8,
    "state_house_2022": 71,
    "state_senate_2022": 47,
}


def district_sort_key(value: str) -> tuple[int, str]:
    match = re.fullmatch(r"(\d+)([A-Z]*)", value)
    if not match:
        raise ValueError(f"Unexpected district label: {value}")
    return int(match.group(1)), match.group(2)


def load_sbe_districts(plan: str):
    path = DATA / "openelections" / "md_sbe" / f"{ELECTION_DATE}__md__general__precinct_districts.csv"
    by_precinct = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            county = COUNTY_FIPS.get(norm_name(row["county"]))
            if county is None:
                raise ValueError(f"Unknown county: {row['county']}")
            if plan.startswith("congressional"):
                district = str(int(row["congressional"]))
            elif plan == "state_house_2022":
                match = re.fullmatch(r"0*(\d+)([A-Z]*)", row["legislative"])
                if not match:
                    raise ValueError(f"Unknown legislative district: {row['legislative']}")
                district = f"{int(match.group(1))}{match.group(2)}"
            else:
                district = str(int(row["legislative"][:2]))
            by_precinct[(county, norm_code(row["precinct"]))] = [(district, 1.0)]
    return by_precinct, {}


def load_mcrc_with_2024_bridge(plan: str):
    direct, county_fallback = load_bef_crosswalk(plan)
    combined = dict(direct)
    bridge = defaultdict(list)
    path = DATA / "crosswalks_vtd20" / "precinct2024_to_vtd20.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            source_county, source_code = row["source"].split(" - ", 1)
            target_county, target_code = row["target"].split(" - ", 1)
            source = (COUNTY_FIPS[norm_name(source_county)], norm_code(source_code))
            target = (COUNTY_FIPS[norm_name(target_county)], norm_code(target_code))
            bridge[source].append((target, float(row["allocation_weight"])))
    for source, links in bridge.items():
        if source in combined or not links:
            continue
        allocations = defaultdict(float)
        for target, bridge_weight in links:
            if target[0] != source[0]:
                allocations.clear()
                break
            district_weights, _method = resolve_vtd(*target, direct)
            if not district_weights:
                allocations.clear()
                break
            for district, district_weight in district_weights:
                allocations[district] += bridge_weight * district_weight
        total = sum(allocations.values())
        if total > 0:
            combined[source] = [(district, weight / total) for district, weight in allocations.items()]
    return combined, county_fallback


def mcrc_match_diagnostics(vote_rows, combined):
    direct, _fallback = load_bef_crosswalk("congressional_2021_mcrc")
    votes = defaultdict(int)
    keys = defaultdict(set)
    for row in vote_rows:
        key = (str(row["county"]), norm_code(str(row["precinct"])))
        if resolve_vtd(*key, direct)[0]:
            method = "legacy_bef"
        elif key in combined:
            method = "2024_vtd20_bridge"
        else:
            method = "county_imputation"
        votes[method] += int(row["votes"])
        keys[method].add(key)
    return {f"{method}_votes": votes[method] for method in ("legacy_bef", "2024_vtd20_bridge", "county_imputation")} | {
        f"{method}_precincts": len(keys[method]) for method in ("legacy_bef", "2024_vtd20_bridge", "county_imputation")
    }


def main() -> None:
    generated_at = datetime.now(timezone.utc).isoformat()
    manifest_entries = {"district_contests": [], "district_contests_2021": []}
    for contest_type, office in CONTESTS.items():
        vote_rows, candidates = load_vote_rows(ELECTION_DATE, office)
        if not vote_rows:
            raise RuntimeError(f"No 2026 precinct rows for {office}")
        if contest_type == "governor":
            candidates = {party: ticket_nominee(name) for party, name in candidates.items()}
        input_votes = sum(int(row["votes"]) for row in vote_rows)
        for plan, expected_districts in PLANS_2026.items():
            plan_info = PLANS[plan]
            enacted = plan != "congressional_2021_mcrc"
            results, diagnostics, _unmatched = aggregate(
                vote_rows, candidates, plan,
                crosswalk_loader=load_sbe_districts if enacted else load_mcrc_with_2024_bridge,
            )
            if not enacted:
                combined, _fallback = load_mcrc_with_2024_bridge(plan)
                diagnostics.update(mcrc_match_diagnostics(vote_rows, combined))
            results = {
                district: {
                    "dem_votes": row["dem_votes"],
                    "rep_votes": row["rep_votes"],
                    "other_votes": row["other_votes"],
                    "total_votes": row["total_votes"],
                    **{key: value for key, value in row.items()
                       if key not in {"dem_votes", "rep_votes", "other_votes", "total_votes"}},
                }
                for district, row in sorted(results.items(), key=lambda item: district_sort_key(item[0]))
            }
            if int(diagnostics["allocated_votes"]) != input_votes or len(results) != expected_districts:
                raise RuntimeError(f"2026 {contest_type}/{plan}: incomplete allocation")
            if enacted and diagnostics["direct_geographic_vote_coverage_pct"] != 100.0:
                raise RuntimeError(f"2026 {contest_type}/{plan}: official district lookup incomplete")
            scope = str(plan_info["scope"])
            output_name = str(plan_info["output"])
            filename = f"{scope}_{contest_type}_2026.json"
            payload = {
                "meta": {
                    "status": "direct_sbe_precinct_district" if enacted else "modern_precinct_crosswalk",
                    "scope": scope,
                    "contest_type": contest_type,
                    "year": 2026,
                    "district_lines_year": plan_info["lines_year"],
                    "vtd_vintage": 2026 if enacted else 2020,
                    "generated_at_utc": generated_at,
                    "source": (
                        "Maryland SBE 2026 precinct returns and reported district assignments"
                        if enacted else "Maryland SBE 2026 precinct returns via 2020-block official-BEF crosswalk"
                    ),
                    "input_file": "data/openelections/md_sbe/20261103__md__general__precinct.csv",
                    "crosswalk": (
                        "data/openelections/md_sbe/20261103__md__general__precinct_districts.csv"
                        if enacted else [
                            f"data/crosswalks_bef/{plan_info['crosswalk']}",
                            "data/crosswalks_vtd20/precinct2024_to_vtd20.csv",
                        ]
                    ),
                    "county_constrained_aggregation": True,
                    "county_constrained_method": (
                        "Sum each precinct's votes in its SBE-reported district."
                        if enacted else
                        "Preserve each county/party total exactly; bridge 2024 precincts through "
                        "VTD20 to the MCRC crosswalk; allocate remaining unmatched precincts with "
                        "county-local evidence; largest-remainder "
                        "round within each county/party; then sum county contributions into districts."
                    ),
                    "diagnostics": diagnostics,
                },
                "general": {"results": results},
            }
            output = DATA / output_name / filename
            output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            entries = manifest_entries[output_name]
            entries.append({
                "scope": scope,
                "contest_type": contest_type,
                "year": 2026,
                "file": filename,
                "rows": len(results),
                "districts": len(results),
                "total_votes": input_votes,
                "dem_total": sum(int(row["dem_votes"]) for row in results.values()),
                "rep_total": sum(int(row["rep_votes"]) for row in results.values()),
                "other_total": sum(int(row["other_votes"]) for row in results.values()),
                "major_party_contested": True,
                "match_coverage_pct": diagnostics["direct_geographic_vote_coverage_pct"],
                "precinct_crosswalk": True,
                "vtd_vintage": 2026 if enacted else 2020,
                "allocation_method": (
                    "direct_2026_sbe_precinct_district"
                    if enacted else "county_constrained_2026_precinct_to_2024_vtd20_to_mcrc_bef_crosswalk"
                ),
            })
            print(
                f"2026 {contest_type} {plan}: {input_votes} votes; "
                f"{diagnostics['direct_geographic_vote_coverage_pct']:.2f}% geographic linkage"
            )
    for output_name, entries in manifest_entries.items():
        merge_manifest(output_name, entries)


if __name__ == "__main__":
    main()
