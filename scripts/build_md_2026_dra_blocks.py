"""Allocate SBE 2026 statewide precinct returns to 2020 blocks for DRA."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from build_md_2008_sbe_president_proxy import COUNTY_FIPS, norm_name
from build_md_bef_crosswalks import DATA, reader_from_zip


GEOMETRY_URL = "https://opendata.maryland.gov/api/v3/views/mcyz-p6xd/query.geojson?accessType=DOWNLOAD"
ELECTION_DATE = "20261103"
CONTESTS = {
    "governor": "Governor",
    "comptroller": "Comptroller",
    "attorney_general": "Attorney General",
    "us_house": "U.S. House",
    "state_senate": "State Senator",
    "house_of_delegates": "House of Delegates",
}
PARTIES = ("D", "R", "O")


def precinct_code(label: str, county: str, vote_codes: dict[str, set[str]]) -> str:
    numbers = re.findall(r"\d+", label or "")
    if len(numbers) >= 2:
        return f"{int(numbers[0]):03d}-{int(numbers[1]):03d}"
    if len(numbers) == 1:
        prefix = f"{int(numbers[0]):03d}-"
        matches = [code for code in vote_codes[county] if code.startswith(prefix)]
        if len(matches) == 1:
            return matches[0]
    return ""


def vote_inputs():
    path = DATA / "openelections" / "md_sbe" / f"{ELECTION_DATE}__md__general__precinct.csv"
    votes = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    vote_codes = defaultdict(set)
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["office"] not in CONTESTS.values():
                continue
            county = COUNTY_FIPS[norm_name(row["county"])]
            key = (county, row["precinct"])
            vote_codes[county].add(row["precinct"])
            party = "D" if row["party"] == "DEM" else "R" if row["party"] == "REP" else "O"
            votes[row["office"]][key][party] += int(row["votes"])
    return votes, vote_codes


def district_lookup():
    path = DATA / "openelections" / "md_sbe" / f"{ELECTION_DATE}__md__general__precinct_districts.csv"
    lookup = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            county = COUNTY_FIPS[norm_name(row["county"])]
            lookup[(county, row["precinct"])] = (row["congressional"], row["legislative"])
    return lookup


def load_precinct_geometry(path: Path | None, vote_codes):
    if path:
        raw = path.read_bytes()
    else:
        request = urllib.request.Request(GEOMETRY_URL, headers={"User-Agent": "MDPrecinctMap/1.0"})
        with urllib.request.urlopen(request, timeout=180) as response:
            raw = response.read()
    features = json.loads(raw)["features"]
    by_county = defaultdict(list)
    for feature in features:
        props = feature["properties"]
        county = str(props.get("county") or "")[-3:]
        code = precinct_code(str(props.get("label") or ""), county, vote_codes)
        if not code or not feature.get("geometry"):
            continue
        by_county[county].append(((county, code), shape(feature["geometry"])))
    trees = {}
    for county, rows in by_county.items():
        trees[county] = (STRtree([geometry for _key, geometry in rows]), [key for key, _geometry in rows])
    return trees, len(features)


def block_weights():
    path = DATA / "md_2024_gen_2020_blocks_csv.zip"
    weights = {}
    with zipfile.ZipFile(path) as archive:
        filename = next(name for name in archive.namelist() if name.endswith(".csv"))
        with archive.open(filename) as handle:
            for row in csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8-sig")):
                weights[row["GEOID20"]] = max(0.0, float(row["VAP_MOD"] or 0))
    return weights


def assign_blocks(trees, weights):
    reader = reader_from_zip(DATA / "tl_2020_24_tabblock20.zip")
    by_precinct = defaultdict(list)
    block_count = 0
    nearest = 0
    nearest_weight = 0.0
    total_weight = 0.0
    missing_counties = set()
    for record in reader.iterRecords():
        row = record.as_dict()
        block = str(row["GEOID20"])
        county = str(row["COUNTYFP20"])
        if county not in trees:
            missing_counties.add(county)
            continue
        point = Point(float(row["INTPTLON20"]), float(row["INTPTLAT20"]))
        total_weight += weights[block]
        tree, keys = trees[county]
        indices = tree.query(point, predicate="intersects")
        if len(indices):
            index = min((int(i) for i in indices), key=lambda i: keys[i])
        else:
            index = int(tree.nearest(point))
            nearest += 1
            nearest_weight += weights[block]
        by_precinct[keys[index]].append(block)
        block_count += 1
    reader.close()
    if missing_counties:
        raise RuntimeError(f"Missing geometry counties: {sorted(missing_counties)}")
    if set(weights) != {block for blocks in by_precinct.values() for block in blocks}:
        raise RuntimeError("VAP weights do not cover exactly the 2020 Maryland blocks")
    return by_precinct, block_count, nearest, nearest_weight, total_weight


def fallback_blocks(key, by_precinct, districts):
    county, _code = key
    congressional, legislative = districts[key]
    eligible = [
        block for source, blocks in by_precinct.items()
        if source[0] == county and districts.get(source) == (congressional, legislative)
        for block in blocks
    ]
    if not eligible:
        eligible = [
            block for source, blocks in by_precinct.items()
            if source[0] == county and districts.get(source, (None, None))[0] == congressional
            for block in blocks
        ]
    if not eligible:
        eligible = [block for source, blocks in by_precinct.items() if source[0] == county for block in blocks]
    if not eligible:
        raise RuntimeError(f"No county blocks for {key}")
    return eligible


def apportion(votes: int, blocks: list[str], weights: dict[str, float]) -> dict[str, int]:
    if votes == 0:
        return {}
    raw_weights = [weights[block] for block in blocks]
    total_weight = sum(raw_weights)
    if total_weight <= 0:
        raw_weights = [1.0] * len(blocks)
        total_weight = float(len(blocks))
    raw = [votes * weight / total_weight for weight in raw_weights]
    whole = [math.floor(value) for value in raw]
    remainder = votes - sum(whole)
    order = sorted(range(len(blocks)), key=lambda i: (raw[i] - whole[i], blocks[i]), reverse=True)
    for index in order[:remainder]:
        whole[index] += 1
    return {block: count for block, count in zip(blocks, whole) if count}


def build_files(output: Path, votes, by_precinct, weights, districts, diagnostics):
    output.mkdir(parents=True, exist_ok=True)
    block_ids = sorted(weights)
    for contest, office in CONTESTS.items():
        totals = defaultdict(lambda: {party: 0 for party in PARTIES})
        fallback_keys = []
        fallback_votes = 0
        for key, party_votes in sorted(votes[office].items()):
            blocks = by_precinct.get(key)
            if not blocks:
                blocks = fallback_blocks(key, by_precinct, districts)
                fallback_keys.append(key)
                fallback_votes += sum(party_votes.values())
            for party in PARTIES:
                for block, count in apportion(party_votes[party], blocks, weights).items():
                    totals[block][party] += count
        path = output / f"md_2026_{contest}_2020_blocks_dra.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(("GEOID20", "D", "R", "Tot"))
            for block in block_ids:
                counts = totals[block]
                writer.writerow((block, counts["D"], counts["R"], sum(counts.values())))
        source = {party: sum(row[party] for row in votes[office].values()) for party in PARTIES}
        actual = {party: sum(row[party] for row in totals.values()) for party in PARTIES}
        if source != actual:
            raise RuntimeError(f"{contest} block totals do not match SBE: {source} != {actual}")
        diagnostics[contest] = {
            "file": path.name,
            "vote_unit": "candidate_votes_including_multi_member_districts" if contest == "house_of_delegates" else "candidate_votes",
            "precincts": len(votes[office]),
            "blocks": len(block_ids),
            "dem_votes": actual["D"],
            "rep_votes": actual["R"],
            "other_votes": actual["O"],
            "total_votes": sum(actual.values()),
            "county_district_fallback_precincts": len(fallback_keys),
            "county_district_fallback_votes": fallback_votes,
            "county_district_fallback_keys": [f"{county}:{precinct}" for county, precinct in fallback_keys],
        }
        print(f"{path}: {len(block_ids)} blocks; {sum(actual.values())} votes; {fallback_votes} fallback votes")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--geometry", type=Path, help="Cached 2026 Maryland precinct GeoJSON")
    parser.add_argument("--output", type=Path, default=DATA / "dra_2026")
    args = parser.parse_args()
    votes, vote_codes = vote_inputs()
    districts = district_lookup()
    trees, geometry_features = load_precinct_geometry(args.geometry, vote_codes)
    weights = block_weights()
    by_precinct, block_count, nearest, nearest_weight, total_weight = assign_blocks(trees, weights)
    diagnostics = {
        "sbe_source": "https://elections.maryland.gov/elections/2026/election_data/GG26_AllPrecincts.csv",
        "precinct_geometry_source": GEOMETRY_URL,
        "block_geometry_source": "data/tl_2020_24_tabblock20.zip",
        "block_weight_source": "data/md_2024_gen_2020_blocks_csv.zip:VAP_MOD",
        "allocation_method": "2020 block internal point in 2026 precinct polygon; largest remainder by block VAP_MOD",
        "geometry_features": geometry_features,
        "blocks_assigned": block_count,
        "blocks_using_nearest_precinct": nearest,
        "nearest_precinct_block_weight": nearest_weight,
        "all_block_weight": total_weight,
    }
    build_files(args.output, votes, by_precinct, weights, districts, diagnostics)
    (args.output / "manifest.json").write_text(json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
