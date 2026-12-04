"""Keep district result JSONs in numeric order with vote totals after party votes."""

from __future__ import annotations

import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "data"
FOLDERS = ("district_contests", "district_contests_2021", "district_contests_historical_proxy")
VOTE_FIELDS = ("dem_votes", "rep_votes", "other_votes", "total_votes")


def district_key(label: str) -> tuple[int, str]:
    match = re.fullmatch(r"(\d+)([A-Za-z]*)", label)
    return (int(match.group(1)), match.group(2).upper()) if match else (10**9, label)


def ordered_row(row: dict) -> dict:
    return {
        **{field: row[field] for field in VOTE_FIELDS if field in row},
        **{field: value for field, value in row.items() if field not in VOTE_FIELDS},
    }


def main() -> None:
    changed = 0
    examined = 0
    for folder in FOLDERS:
        for path in sorted((ROOT / folder).rglob("*.json")):
            if path.name == "manifest.json":
                continue
            original = path.read_text(encoding="utf-8")
            payload = json.loads(original)
            general = payload.get("general", {})
            results = general.get("results")
            if not isinstance(results, dict):
                continue
            examined += 1
            general["results"] = {
                district: ordered_row(row)
                for district, row in sorted(results.items(), key=lambda item: district_key(item[0]))
            }
            rendered = json.dumps(payload, indent=2) + "\n"
            if rendered != original:
                if json.loads(rendered) != json.loads(original):
                    raise RuntimeError(f"Value changed while ordering {path}")
                path.write_text(rendered, encoding="utf-8")
                changed += 1
    print(f"Ordered {changed} of {examined} district JSON files")


if __name__ == "__main__":
    main()
