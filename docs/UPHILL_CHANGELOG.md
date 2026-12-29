# v1 to v2

Each entry: what changed, what was measured, and why it matters to a map-making review pipeline such as AI Map Making at GrabMaps. The workflow fit is a proposal built on public information, not a description of internal systems.

## 1. KartaView fetch: complete instead of truncated
- **v1:** the Cluj-Napoca run hit the 240 s budget and kept partial coverage (8,001 photos, 88 query points).
- **v2:** complete in 23 s (49 tiles, 54 pages, 4 workers). Candidates, tiers and freshness match v1 on Cluj, PIK 2 and Bekasi.
- **How:** pages are requested newest upload first. A photo cannot be shot after it was uploaded, so paging stops at the first page uploaded before the baseline scene. Tiles are sized in metres, cached one by one and resumed after a failure.
- **Honesty flags:** failed tiles are listed, and nearby candidates get `kv_coverage: partial`, so "no imagery" is not confused with "not fetched". Candidates with no imagery nearby get one extra look so stale-only evidence still shows.
- **API notes:** page size above 100 returns nothing without an error. `orderBy=id` was found by testing; the cutoff assumes ids follow upload order, which held in the samples checked. Device clock errors could break "shot before upload".
- **Why it matters:** a silent gap in street-level evidence lowers the priority of real changes.

## 2. Review-queue exports
- `export --format maproulette`: one task per candidate with instructions and iD, JOSM and KartaView links.
- `export --format csv`: ranked queue (priority, freshness, shape, area), safe to open in a spreadsheet.
- `export --format eval`: detections JSON for the dynamic-world-map-eval spatial matcher (`spatial-eval --candidate file.json`). Tested against that matcher on the Jakarta areas. Its ground truth is AI-labelled and built from detector output, so it compares detector settings, not survey accuracy.
- **Why it matters:** a detector is only useful once its output lands in a queue that can be worked and measured.

## 3. Triage map
- `report` writes one HTML file: satellite / OSM toggle, P1/P2/P3 colours, filters, one-click editor links. Leaflet 1.9.4 is pinned with integrity hashes; tiles and Leaflet need a network connection. Check the tile providers' usage terms before sharing widely.
- **Why it matters:** a reviewer or a PM can judge a corridor without installing GIS tools.

## 4. Batch, CI and Overpass hardening
- `batch --config` runs several corridors, isolates failures and writes one table and one map.
- A truncated Overpass answer is now rejected. Caching it would have made mapped roads look new.
- A second pass over the mirrors after a pause. In testing, two of three corridors failed once because every mirror timed out or errored.
- GitHub Actions runs the tests on Python 3.11, 3.12 and 3.13.

## Not done yet
- No human-verified ground truth. This is the main gap before quoting precision.
- 10 m pixels still miss narrow alleys that matter for two-wheel routing.
- MapRoulette output is a file; no challenge was created and nothing was uploaded to OpenStreetMap.

# v2 to v3

## 1. Multi-scene median composite (--composite-scenes, default 1)
- Per-scene SCL masking, per-pixel nanmedian, coverage report; target and persistence windows never overlap.
- Measured: on a 35.5%-masked HCMC target, 6 scenes over 60 days took clear pixels from 64.5% to 100% and candidates from 2 to 15 (10 of 13 from a clear-target run). A 30-day, 4-scene run reached 91.7% clear and stayed at 2 candidates.
- So: coverage gain is real; detection gain is not proven. The 60-day result includes the reference's clear scene.
- On clear anchors the candidate set still shifts (Cluj: only 1 of 5 matched), so the default stays single-scene.

## 2. Fragment merge (--merge-radius-m, default 20)
- Single-linkage on nearest pixel distance, road-like strips protected, merged_component_count on every candidate.
- Measured: no merges at 20 m in PIK 2, Bekasi, Cluj or HCMC; one at 30 m in PIK 2. Precision was not measured.

## 3. Ho Chi Minh City run and three-geography comparison
- 16 candidates (8 Tier 1), 137 post-baseline KartaView photos in the bbox. Not verified by a person. Table in the README.

## Still not done
- No human-verified ground truth, for HCMC or anywhere else.
- No haze or cloud model beyond SCL.

# v3 to v4 (0.4.0)

## 1. OSM building and construction context (`--fetch-buildings`)
- Per candidate: building overlap, construction overlap, `in_osm_construction_zone`, `review_lane`, lane-aware `review_action`. Carried into CSV (three columns appended at the end), MapRoulette and the triage map.
- Coverage is sampled at 2 m inside each 10 m pixel; multipolygon holes are respected; unclosed shapes are skipped and counted.
- Design choice: a linear change inside a construction zone stays a road candidate, because new estate roads appear exactly there.
Measured on 37 candidates across the four corridors (PIK 2 pinned, Bekasi, Cluj, HCMC):

- **0 candidates became building churn.** The highest building overlap of any candidate was 0.9%, so no threshold above that changes anything. The road buffer and the vegetation-loss rule already keep most built-up pixels out of the queue.
- **4 candidates moved to construction churn** (inside a mapped `landuse=construction` polygon, not road-shaped).
- **5 road candidates**, 28 other unmapped area changes.
- Candidates, tiers, areas and positions are identical to the runs without context. Context only adds labels.
- None of the lanes has been checked by a person, so this shows what the split does, not that it is right.
- Overpass was overloaded on the first Bekasi attempt (all mirrors failed twice). The run completed without lanes as designed, and a retry succeeded.

## 2. `summary` command
- Markdown and JSON comparison across run directories. New runs record AOI area, clipped OSM road length, drivable road density, usable land pixels and the share of drivable road with a post-baseline KartaView photo within 30 m.
- That last figure is low everywhere (0.0% to 5.7%). Candidate-level freshness can look much better (up to 50%) because candidates match photos within 150 m.
- **Why it matters:** it separates "few changes" from "little to check them with" before picking a pilot corridor.

## Still not done
- No human-verified ground truth, so neither detection nor lane accuracy is measured.
- OSM context is today's state; no historical snapshot at the baseline date.
- The sample runs pin the scenes of the earlier runs; PIK 2 uses the `pik2_pinned` set, the one in the README's earlier comparison.


## 10. v0.5.0: Missing-road recall (baseline-dated OSM, directional linear roads, recall-test CLI, optional S1-RTC)
- **Trigger:** A missing-road recall test across all four corridors (42 drivable OSM road segments >= 100 m added after the 2024 baseline) found v0.4.0 caught **0/42 (0.0%)**, even when switched to 2024 baseline roads.
- **Root causes found on dev corridors (`pik2_pinned`, `cluj_floresti_baciu`):**
  1. Current-OSM road buffering suppressed roads mapped after baseline.
  2. Sen2Cor `SCL == 6` falsely flagged dry urban concrete/asphalt as water (61/62 baseline and 66/67 target water pixels on PIK 2 new roads had `MNDWI < 0`), and 2-px (20 m) union water dilation erased coastal/canal and land-reclamation roads (30% of all later-mapped road pixels).
  3. Bright concrete/asphalt paving dropped NDVI (`z_ndvi = -3.6`) and raised visible albedo (`z_alb = +5.1`) without pushing `z_ndbi` or `z_bsi` above +2.5.
  4. 1-px morphological opening and 1,500 m² min area erased 10–20 m wide linear roads, while 100% of dev reference segments connected within 24–35 m of existing baseline roads.
- **What changed:**
  - Baseline-dated Overpass attic queries by default (`--osm-snapshot baseline|current`, `--current-osm`, `--osm-date`).
  - Stricter water mask (`SCL == 6` requires `MNDWI > -0.05`; target-only 1-px dilation for road detection) + bright-paving rule.
  - Pure-NumPy 4-orientation `directional_ridge` filter (`morph.py`) powering the default `linear_change` branch (600 m² min area, >= 60 m skeleton, >= 2.4 elongation, <= 25 m width, <= 50 m baseline connectivity) and opt-in `--existing-roads` branch, plus 0–100 `road_score`.
  - Optional Planetary Computer Sentinel-1 RTC backscatter annotation (`sentinel1.py`, `--s1-rtc`, zero new dependencies).
  - First-class `open-map-change recall-test` CLI command (`recall.py`) with dev/held-out split aggregation and explicit non-human-verified caveats.
- **Measured before -> after (dev tuned on PIK 2 + Cluj; strictly held-out on Bekasi + HCMC Thu Duc):**
  - **All 4 corridors:** `0/42 (0.0%)` -> **`11/42 (26.2%)`** (22.3% length-weighted, 241 cands / 69.0 ha) default; **`16/42 (38.1%)`** (29.5% length-weighted, 392 cands / 85.6 ha) with `--existing-roads`.
  - **Held-out (`bekasi` + `hcmc_thuduc`):** `0/25 (0.0%)` -> **`8/25 (32.0%)`** (27.0% length-weighted, 102 cands / 35.4 ha, 7.8 hits/100 cands) default; **`10/25 (40.0%)`** (30.5% length-weighted, 191 cands / 45.0 ha) with `--existing-roads`.
- **What didn't work / limitations:**
  - Single-pass Sentinel-1 RTC speckle (`|z| ~ 0.5-1.2` on 10 m roads) is too noisy for standalone thin-road detection; kept as optional corroboration only.
  - Pre-existing late-mapped roads (most of Cluj) have near-zero temporal change and cannot be found by change detection alone; `--existing-roads` catches some (1/11 -> 4/11) at higher candidate volume.
  - Pure geometric `road_score` under-ranks shorter strong paved roads vs longer faint strips (top-25/corridor recall is 4/42 vs 11/42 full queue).
  - All 42 reference positives are OSM diffs, not human-verified ground truth.

## 11. v0.6.0: priority ranking for the review queue, and Overpass failure handling

- **Ranking rule:** `priority_score` = max(percentile rank of skeleton length, percentile rank of low change strength), within each run. Chosen on dev only; held-out scored once. Default for `recall-test` top-K; `--rank-by road_score` restores v0.5. `road_score` stays as a field.
- **Top-K segments hit per corridor (default mode; labels = later-mapped OSM roads, not human-verified):**

| Split | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Dev (17) | road_score | 0 | 0 | 1 | 3 | 3 |
| Dev (17) | priority_score | 3 | 3 | 3 | 3 | 3 |
| Held-out (25) | road_score | 0 | 4 | 8 | 8 | 8 |
| Held-out (25) | priority_score | 4 | 6 | 8 | 8 | 8 |

- **Did not work:** regularised logistic regression over percentile features did not generalise in leave-one-dev-corridor-out checks (top-10 0/17). Leave-one-dev-corridor-out also showed that the 21 rules tied for best on dev cannot be separated reliably with 3 detectable dev positives. Merging collinear linear fragments (30-150 m gaps) did not improve dev top-K recall and was not shipped.
- **Overpass:** retries with exponential backoff across mirrors; zero-road answers are failures, not "no roads"; stale cache fallback is marked degraded; otherwise exit code 3 with no output; `--allow-empty-osm` opt-out. Replayed the stress mocks: timeout and empty answers now exit 3 with a clear message instead of a traceback or a 101 -> 256 queue.
- **Still open:** recall itself (most later-mapped segments are never proposed), human-verified labels, and Bekasi ranking.
