# Maryland 2026 DRA block election imports

The six CSVs contain one row for each of Maryland's 83,827 2020 Census
blocks. The first field is the 15-digit `GEOID20`; `D`, `R`, and `Tot` are whole
vote counts. In DRA 2020, import each file as a separate **Election** dataset
for Maryland and set the three field short captions to **D**, **R**, and
**Tot**. DRA derives Other votes as `Tot - D - R`.

| File | Contest |
| --- | --- |
| `md_2026_governor_2020_blocks_dra.csv` | Governor |
| `md_2026_comptroller_2020_blocks_dra.csv` | Comptroller |
| `md_2026_attorney_general_2020_blocks_dra.csv` | Attorney General |
| `md_2026_us_house_2020_blocks_dra.csv` | U.S. House |
| `md_2026_state_senate_2020_blocks_dra.csv` | State Senate |
| `md_2026_house_of_delegates_2020_blocks_dra.csv` | House of Delegates |

The House of Delegates file sums **candidate votes** by party. In multi-member
districts, a voter can vote for more than one candidate, so its `Tot` is not a
ballot count and may be higher than turnout. Treat its DRA partisan summary as
a candidate-vote measure, not directly comparable to the single-member races.

These are estimates at block level, not SBE-reported block returns. The source
votes are [SBE's 2026 precinct results](https://elections.maryland.gov/elections/2026/election_data/index.html).
The [2026 Maryland precinct polygons](https://catalog.data.gov/dataset/maryland-precincts-2026-b0a8d)
place 2020 Census block internal points into precincts. Within each precinct,
whole votes are apportioned by 2020 block modified voting-age population
(`VAP_MOD`) from the local RDH block file. Each precinct/party total is
preserved exactly.

Four SBE precincts are absent from the available geometry. Their votes are
distributed among blocks in the same county and SBE-reported congressional and
legislative districts. Blocks whose internal point misses every county
precinct polygon use the nearest precinct in that county. The exact counts and
source URLs are in `manifest.json`. Every output's statewide party totals
equal the OpenElections-style SBE precinct file.

Rebuild from the project root with:

```powershell
python scripts/build_md_2026_dra_blocks.py
```

The builder downloads the current Maryland Open Data geometry unless you pass
`--geometry path/to/cached.geojson`. DRA's [custom dataset guide](https://medium.com/dra-2020/custom-datasets-in-dra-2020-78caf23e980d)
documents the block GEOID and election field requirements.
