# open-map-change-detector

Find road and land-surface changes that are **missing from OpenStreetMap**, for any bounding box, using only open data:

| Source | Role | Licence |
| --- | --- | --- |
| Copernicus Sentinel-2 L2A, via Element84 Earth Search STAC + sentinel-cogs | multi-temporal overhead change | Copernicus Sentinel data, free and open |
| OpenStreetMap via Overpass (mirror fallback + cache) | road network to diff against; optional building and construction-site context | ODbL |
| KartaView 2.0 API | street-level freshness check | CC BY-SA 4.0 |

No API keys, no proprietary data. Every HTTP call has a hard timeout of 20 s or less, and Overpass falls back across mirrors.

## Architecture

~~~mermaid
flowchart LR
  A[--bbox] --> B[stac.py<br/>auto-pick baseline / target / persistence<br/>Sentinel-2 L2A, local SCL cloud check]
  A --> C[osm.py<br/>Overpass highway=* ways<br/>road buffer raster]
  A --> D[kartaview.py<br/>KartaView photos in bbox]
  B --> E[detector.py<br/>dNDVI / dNDBI / dBSI robust z-scores]
  E --> F[SCL cloud/shadow + NDWI/MNDWI water mask]
  F --> G[2-pass persistence check]
  G --> H[remove pixels within road buffer of mapped OSM roads]
  C --> H
  H --> I[components, fragment merge,<br/>shape scoring<br/>linear_corridor / parcel_edge / parcel]
  I --> J[temporal KartaView fusion<br/>post-baseline only to Tier 1]
  D --> J
  J --> K[GeoJSON + JSON summary + PNG diagnostic<br/>review priority P1/P2/P3]
~~~

Pipeline stages:

1. **Scene selection** (stac.py). Searches Sentinel-2 L2A for the bbox, keeps one MGRS tile that fully covers it, and probes the lowest-cloud candidates by reading SCL over the AOI itself. Scene-level cloud cover describes the whole 110 km tile, so the local check matters in cloudy tropical cities. The baseline is season-matched to the target. The persistence pass is chosen 15-50 days after the target so it stays in the same season.
2. **Spectral change** (detector.py). Vegetation loss (dNDVI < -z) combined with built-up or bare-soil gain (dNDBI or dBSI > z). Each index difference is normalised with median/MAD so scene-wide brightness or phenology offsets cancel out.
3. **Masking**. SCL classes for cloud, shadow, cirrus, snow and nodata, plus water from SCL 6, NDWI and MNDWI, unioned over the dates and dilated.
4. **Persistence**. The change must also appear in the later pass, which removes transient artefacts.
5. **OSM gap** (osm.py). Every highway=* way is rasterised and buffered by --road-buffer (default 20 m). Anything inside the buffer counts as already mapped, so every output candidate is absent from OSM roads. Each candidate reports its distance to the nearest mapped road.
Optional before step 2: with --composite-scenes N, each date role is a per-pixel median of up to N SCL-masked scenes. After step 5, candidate blobs within --merge-radius-m are merged.

6. **Shape scoring**. PCA elongation and the minimum-area rectangle separate linear_corridor (unmapped road candidate) from parcel. A linear strip whose surroundings show the same directional change, or that hugs a larger changed component, is relabelled parcel_edge: the rim of a clearing, not a distinct road. Very elongated corridors (elongation >= 4) are never demoted.
7. **Temporal street-level fusion** (kartaview.py). KartaView photos within --kv-radius (default 150 m) are split into **post-baseline** (captured strictly after the baseline scene date) and **stale**. Only post-baseline photos can promote a candidate to Tier 1. Candidates whose only nearby photos predate the baseline are marked stale_kv_only.

| Tier | Meaning | Review priority |
| --- | --- | --- |
| Tier 1 | satellite change + OSM gap + post-baseline KartaView capture nearby | P1 |
| Tier 2 | linear corridor + OSM gap, no fresh street-level imagery | P2 |
| Tier 3 | parcel clearing, earthwork or parcel-edge strip | P3 |

## Install

~~~bash
pip install -e .
~~~

Python 3.10+. Dependencies: numpy, rasterio, affine, pillow.

## CLI

~~~bash
open-map-change run --name pik2 --bbox 106.704,-6.106,106.736,-6.076 \
  --baseline-year 2024 --target-year 2026 --out-dir outputs/pik2

# 3rd-city generalisation: Cluj-Napoca outskirts (Floresti / Baciu)
open-map-change run --name cluj_floresti_baciu --bbox 23.48,46.73,23.54,46.77 \
  --baseline-year 2024 --target-year 2026 --out-dir outputs/cluj_floresti_baciu
~~~

Useful options: --composite-scenes 1, --composite-window-days 60, --merge-radius-m 20, --road-buffer 20, --kv-radius 150, --min-area 1500, --z-thr 2.5, --months 6-9 (season window), --no-persist, --no-kartaview, --refresh, --cache-dir. To reproduce a specific scene set, pin scenes with --baseline-scene, --target-scene and --persistence-scene.

Outputs in --out-dir:

- <name>_candidates.geojson: candidate polygons plus centroid points, with tier, shape class, spectral deltas, distance to mapped road, KartaView hits tagged post_baseline / stale_pre_baseline, review_priority, review_action and street_level_freshness.
- <name>_summary.json: scenes and dates, parameters, counts, ablation by stage, and all candidates.
- <name>_diagnostic.png: baseline RGB, target RGB, and an overlay of OSM roads, unmapped change and candidates coloured by tier.


## Cloudy cities: multi-scene median composite

~~~bash
open-map-change run --name hcmc_thuduc --bbox 106.815,10.820,106.850,10.852 --composite-scenes 6 --out-dir outputs/hcmc
~~~

--composite-scenes N (default 1, the single-scene behaviour) takes the automatically chosen scene for each role and adds up to N-1 others, at most one per date, within --composite-window-days (default 60; the persistence window is capped at 30). Each scene is masked with SCL, then every band is reduced with a per-pixel nanmedian. Pixels with no clear observation stay masked. The summary's composite.roles block lists the scenes and reports valid_pct, anchor_valid_pct, gap_filled_pct, three_plus_obs_pct and mean_obs.

It fills gaps. It does not guarantee better detections: see the measured results below.

## Fragmented blobs: --merge-radius-m

Candidate blobs (each already at least --min-area) whose nearest pixel centres are within the radius are merged; 20 m bridges a one-pixel gap on the 10 m grid, 0 disables. A clearly road-like strip (elongation >= 4) is only merged with another such strip, so a new road is not absorbed by the parcel beside it. Every candidate polygon carries merged_component_count. Merging is chain-like, so large radii can join separate features.

## OSM building and construction context (v0.4.0)

~~~bash
open-map-change run --name bekasi --bbox 106.988,-6.234,107.014,-6.21 --fetch-buildings --out-dir outputs/bekasi
~~~

`--fetch-buildings` (alias `--osm-context`) also queries OSM `building=*` and `landuse=construction` (ways and multipolygon relations). Each candidate gets `osm_building_overlap_pct`, `osm_construction_overlap_pct`, `in_osm_construction_zone` (at least 50% inside) and a `review_lane` that rewrites `review_action`:

| review_lane | Rule, first match wins | What to do |
| --- | --- | --- |
| `mapped_building_churn` | at least 30% on mapped buildings (`--building-overlap-pct`) | check the existing footprints, not a new road |
| `road_candidate` | linear corridor, in or out of a construction zone | trace the road if imagery confirms it |
| `mapped_construction_churn` | not linear, at least 50% in a construction zone | batch review: is the site finished? |
| `unmapped_area_change` | everything else | same action as before |

A road-shaped change inside a construction zone stays a road candidate: the site is mapped, the road is not. Context never removes a candidate or changes its tier or priority; within a priority, CSV and MapRoulette exports list road candidates first. OSM is read as of today, not as of the baseline. If Overpass cannot serve the query, the run finishes without lanes and records `osm_context.status: unavailable`.

Measured on 37 candidates across the four corridors (PIK 2 pinned, Bekasi, Cluj, HCMC):

- **0 candidates became building churn.** The highest building overlap of any candidate was 0.9%, so no threshold above that changes anything. The road buffer and the vegetation-loss rule already keep most built-up pixels out of the queue.
- **4 candidates moved to construction churn** (inside a mapped `landuse=construction` polygon, not road-shaped).
- **5 road candidates**, 28 other unmapped area changes.
- Candidates, tiers, areas and positions are identical to the runs without context. Context only adds labels.
- None of the lanes has been checked by a person, so this shows what the split does, not that it is right.

## Comparing corridors: summary

~~~bash
open-map-change summary examples/pik2_pinned examples/bekasi examples/cluj_floresti_baciu examples/hcmc_thuduc \
  -o corridors.md --json corridors.json
~~~

Takes run directories, `*_summary.json` files or a batch output directory. Values a run did not record show as n/a (outputs from 0.3.0 and earlier have no road length or lanes).

| Corridor | AOI km² | Drivable road km/km² | OSM highway ways | OSM building cover % | Road with fresh KartaView % | Candidates | Candidates with fresh KartaView % | P1 | P2 | P3 | Usable land px % | Composite clear % | Lanes road/area/constr/bldg | Baseline to target |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| pik2_pinned | 11.829 | 11.25 | 1419 | 17.72 | 2.4 | 6 | 33.3 | 2 | 1 | 3 | 39.3 | n/a | 1/4/1/0 | 2024-07-27 to 2026-06-19 |
| bekasi | 7.687 | 26.34 | 3019 | 19.41 | 0.1 | 10 | 20.0 | 2 | 2 | 6 | 80.2 | n/a | 2/6/2/0 | 2024-07-22 to 2026-07-09 |
| cluj_floresti_baciu | 20.378 | 7.76 | 2002 | 5.77 | 0.0 | 5 | 0.0 | 0 | 2 | 3 | 95.1 | n/a | 2/3/0/0 | 2024-08-15 to 2026-09-09 |
| hcmc_thuduc | 13.632 | 11.88 | 1692 | 1.22 | 5.7 | 16 | 50.0 | 8 | 0 | 8 | 76.4 | n/a | 0/15/1/0 | 2024-01-27 to 2026-01-26 |

Read with care: date pairs differ per row. "Road with fresh KartaView" is the share of drivable OSM road length within 30 m of a public KartaView photo taken after that row's baseline; it says nothing about any company's private imagery. PIK 2's usable land is low mainly because water is excluded.

## Review queues, triage map and batch runs

~~~bash
# ranked CSV, MapRoulette challenge, or detections for dynamic-world-map-eval
open-map-change export outputs/pik2/pik2_candidates.geojson --format csv -o queue.csv
open-map-change export outputs/pik2/pik2_candidates.geojson --format maproulette -o challenge.geojson
open-map-change export outputs/pik2/pik2_candidates.geojson --format eval -o detections.json

# interactive Leaflet map from one or more runs
open-map-change report examples/pik2/pik2_candidates.geojson examples/bekasi/bekasi_candidates.geojson -o triage_map.html

# several corridors in one go (JSON, or YAML with PyYAML installed)
open-map-change batch --config examples/batch.json --out-dir outputs/batch
~~~

Sample outputs: [Jakarta map](examples/jakarta_triage_map.html), [Cluj map](examples/cluj_floresti_baciu/triage_map.html) (download and open in a browser), [queues](examples/queues), [batch table](examples/batch/batch_summary.md). What changed since v1: [docs/UPHILL_CHANGELOG.md](docs/UPHILL_CHANGELOG.md).

KartaView fetching runs up to 4 requests at once (`--kv-workers`), stops paging once photos predate the baseline, and resumes from a per-tile cache (`--kv-budget`, default 240 s). Candidates near tiles that could not be fetched carry `kv_coverage: partial`.

## Results

### Jakarta PIK 2 + Bekasi (POC scenes, pinned)

Scenes: PIK 2 baseline 2024-07-27, target 2026-06-19, persistence 2026-09-17. Bekasi baseline 2024-07-22, target 2026-07-09, persistence 2026-10-15.

Ablation, counting components of at least 1,000 m2 across both corridors:

| Stage | Components | Reduction vs raw |
| --- | ---: | ---: |
| Raw RGB / NDVI difference | 370 | 0% |
| Directional spectral rule | 161 | 56.5% |
| + SCL cloud/shadow + water mask + persistence | 30 | 91.9% |
| + 20 m OSM road-buffer mask (unmapped only) | 23 | **93.8%** |

After the minimum-area filter of 1,500 m2, 16 candidates remain: 6 in PIK 2 and 10 in Bekasi. Visual review in the POC (not a ground survey) judged 14 of the 16 to be real surface change (87.5%).

Temporal KartaView fix:

| Candidate | POC v2 | This CLI |
| --- | --- | --- |
| Bekasi clearing, 11,600 m2 (-6.220892, 106.991837), nearest KartaView photo 2024-04-01 | Tier 1 (promoted by a photo taken before the 2024-07-22 baseline) | **Tier 3 / P3**, kv_status = stale_kv_only |
| Bekasi parcel-edge strip, 3,300 m2 (-6.223991, 107.00101) | Tier 2 linear_corridor | Tier 3 parcel_edge |
| PIK 2 ~250 m graded corridor, 12,100 m2 (-6.083630, 106.711275) | Tier 2 linear_corridor | Tier 2 linear_corridor (kept) |

The four remaining Tier 1 candidates all have KartaView captures from 2025-04-16 or 2026-04-17.

Fully automatic scene selection, with no pinned scenes:

- PIK 2: baseline 2024-05-28, target 2026-06-19, persistence 2026-07-27. 11 candidates (1 / 4 / 6 across Tiers 1-3). It finds the same ~250 m corridor (-6.083648, 106.711232).
- Bekasi: baseline 2024-07-12, target 2026-07-09, persistence 2026-08-08. 10 candidates (2 / 2 / 6).

### 3rd city: Cluj-Napoca outskirts (Floresti / Baciu), bbox 23.48,46.73,23.54,46.77

The same command ran unchanged, with no Jakarta-specific paths.

- Scenes, auto-selected on tile MGRS-34TFS: baseline **2024-08-15** (S2B_34TFS_20240815_0_L2A), target **2026-09-09** (S2C_34TFS_20260909_0_L2A), persistence **2026-10-04** (S2A_34TFS_20261004_1_L2A). All three had 0% local cloud or shadow.
- Inputs: 2,002 OSM highway ways and 2,972 KartaView photos (only what is needed around the baseline date; v1 downloaded 8,001 before timing out). The newest photo seen is from 2024-05-31, before the baseline.
- Ablation: 541 raw components, then 41 directional, then 10 masked and persistent, then **9 unmapped** (98.3% fewer than raw).
- **5 unmapped candidates** of at least 1,500 m2: 0 Tier 1, 2 Tier 2, 3 Tier 3.

| Candidate | Tier | Shape | Area | Location (lat, lon) |
| --- | --- | --- | ---: | --- |
| CLUJFLORESTIBACIU-01 | 2 | linear_corridor | 1,500 m2 | 46.762402, 23.512325 |
| CLUJFLORESTIBACIU-02 | 2 | linear_corridor | 3,200 m2 | 46.731354, 23.531360 |
| CLUJFLORESTIBACIU-03 | 3 | parcel | 2,400 m2 | 46.739219, 23.539024 |
| CLUJFLORESTIBACIU-04 | 3 | parcel | 1,900 m2 | 46.734621, 23.488148 |
| CLUJFLORESTIBACIU-05 | 3 | parcel_edge | 7,300 m2 | 46.769054, 23.533872 |

The first Cluj run picked a 2026-11-08 persistence pass. Late-autumn phenology had weakened the change signal by then, and the persistence check vetoed every candidate. The persistence window is now capped at 50 days after the target, which fixed this.

Cluj candidates have not been visually verified. Treat them as review-queue items.

### 4th area, 2nd SEA metro: Ho Chi Minh City (Thu Duc), bbox 106.815,10.820,106.850,10.852

Run live with automatic scene selection: baseline 2024-01-27, target 2026-01-26, persistence 2026-03-17, all with 0% local cloud or shadow. 1,692 OSM highway ways, 359 KartaView photos fetched. **16 candidates: 8 Tier 1, 0 Tier 2, 8 Tier 3**, all classed as parcel (no unmapped-road corridor). [Triage map](examples/hcmc_thuduc/triage_map.html), [GeoJSON](examples/hcmc_thuduc/hcmc_thuduc_candidates.geojson), [summary](examples/hcmc_thuduc/hcmc_thuduc_summary.json).

**These candidates have not been verified by a person.** Tier 1 means a KartaView photo taken after the baseline is nearby, not that the photo was checked.

### Three geographies compared (single scene, 20 m merge)

| | Jakarta PIK 2 | Jakarta Bekasi | Cluj-Napoca | HCMC Thu Duc |
| --- | ---: | ---: | ---: | ---: |
| Area, km2 | 11.7 | 7.6 | 20.2 | 13.5 |
| OSM road length, km per km2 | 12.5 | 27.2 | 13.3 | 15.6 |
| KartaView photos in bbox taken after baseline | 46 | 2 | 0 | 137 |
| Newest KartaView photo seen | 2025-04-16 | 2026-04-17 | 2024-05-31 | 2026-05-07 |
| Candidates (per km2) | 6 (0.51) | 10 (1.31) | 5 (0.25) | 16 (1.18) |
| Tier 1 / 2 / 3 | 2 / 1 / 3 | 2 / 2 / 6 | 0 / 2 / 3 | 8 / 0 / 8 |

Date pairs differ per area, so candidate density is not a like-for-like change rate. Photo counts come from a fetch that stops paging shortly before the baseline, so they are not all-time totals.

### What v3's composite and merge did

Merge at the default 20 m changed **nothing** in these four areas: 0 merged candidates. At 30 m, PIK 2 went from 6 to 5 (two nearby Tier 1 blobs became one 9,300 m2 candidate); Bekasi, Cluj and HCMC did not change.

Composite (4 scenes) on clear anchor scenes had little or no gap to fill (0.0-0.44%) and still changed the candidate set:

| Area | Single | Composite | Single candidates matched within 60 m |
| --- | ---: | ---: | ---: |
| PIK 2 | 6 | 8 | 5 |
| Bekasi | 10 | 13 | 10 |
| Cluj-Napoca | 5 | 4 | 1 |
| HCMC, dry season | 16 | 15 | 13 |

Cloudy-target stress test in HCMC (target pinned to 2026-09-13, 35.5% of the AOI masked), compared with a clear-target wet-season run (13 candidates, target 2026-10-28):

| Target | Clear pixels | Candidates | Of the 13 reference candidates found |
| --- | ---: | ---: | ---: |
| Single cloudy scene | 64.5% | 2 | 1 |
| 4 scenes, 30-day window | 91.7% | 2 | 1 |
| 6 scenes, 60-day window | 100% | 15 | 10 |

Read this carefully. The 60-day composite includes the reference's own clear 2026-10-28 scene and later passes, so its recovery cannot be credited to gap filling alone. The 30-day run filled 27% of the AOI and recovered nothing extra. Baseline and persistence composites also differ between rows. Agreement with another run is not accuracy.

Use the composite when the best single scene is cloudy, check that three or more observations cover most of the AOI, and compare both queues. Outputs: [examples/composite/](examples/composite/).

### v0.5.0: Missing-Road Recall Test & Road-Shaped Detection

Earlier versions masked detections against the **current** OSM snapshot (suppressing roads mapped after the baseline), dilated a union water mask by 20 m (with Sen2Cor `SCL == 6` falsely flagging dry urban concrete/asphalt as water), and applied 1-px morphological opening + 1,500 m² min area, which erased thin 10–20 m roads. On a recall test built from 42 drivable road segments (>= 100 m) added to OSM after the 2024 baseline across all four corridors, v0.4.0 caught **0 of 42**.

v0.5.0 adds:
- **Baseline-dated OSM road filtering (default):** queries Overpass attic history at the baseline scene date (`[date:"YYYY-MM-DDT00:00:00Z"]`). Use `--current-osm` or `--osm-snapshot current` to mask against current OSM instead.
- **Urban water-mask fix + bright-paving rule:** `SCL == 6` only masks water when `MNDWI > -0.05`; road detection uses target-scene water with 1-px (10 m) dilation so coastal, canal-side and land-reclamation roads are preserved; bright concrete/asphalt paving (`z_ndvi < -t & z_alb > t`) joins `dNDBI` and `dBSI`.
- **Directional linear road-change branch (default; `--no-linear-roads` to disable):** pure-NumPy 4-orientation 1D line/ridge filter (`directional_ridge`) on persistent change channels (`-z_ndvi`, `z_bsi`, `z_ndbi`, `z_alb`, `z_l2`), no 1-px opening, lower min area (`--road-min-area`, default 600 m²), skeleton length >= 60 m, elongation >= 2.4, width <= 25 m, and **connectivity to existing baseline roads** (`--road-max-connect`, default 50 m). Every candidate gets a 0–100 `road_score` and `detection_mode`.
- **Opt-in existing-road ridge branch (`--existing-roads`):** persistent directional `-NDVI` ridge across target & persistence scenes for already-existing unmapped roads (higher recall, higher candidate count).
- **Optional Sentinel-1 RTC backscatter change (`--s1-rtc`):** cloud-proof VV/VH dB change from Microsoft Planetary Computer (no credentials, graceful fallback) as a corroborating annotation (`s1_d_vv_db`, `s1_d_vh_db`, `s1_corroborated`).
- **First-class `open-map-change recall-test` command:** evaluates modes against roads added to OSM after the baseline date, reporting segment recall, length-weighted recall, pixel recall, candidate counts and flagged area.

To avoid tuning on the evaluation set, parameters were chosen on **2 dev corridors** (`pik2_pinned`, `cluj_floresti_baciu`, 17 segments) and evaluated untouched on **2 held-out corridors** (`bekasi`, `hcmc_thuduc`, 25 segments):

| Split / Corridor | `v04_current_osm` (before) | `v05_linear_roads` (default) | `v05_with_existing_roads` (`--existing-roads`) |
| --- | --- | --- | --- |
| **All 4 corridors (42 segs, 12.6 km)** | **0/42 (0.0%)** · 0.0% len · 37 cands (17.0 ha) | **11/42 (26.2%)** · **22.3% len** · 241 cands (69.0 ha) | **16/42 (38.1%)** · **29.5% len** · 392 cands (85.6 ha) |
| **Dev (17 segs, 5.1 km)** | 0/17 (0.0%) · 11 cands (5.5 ha) | 3/17 (17.6%) · 15.3% len · 139 cands (33.6 ha) | 6/17 (35.3%) · 28.0% len · 201 cands (40.6 ha) |
| &nbsp;&nbsp;`pik2_pinned` *(dev)* | 0/6 (0.0%) · 6 cands | 2/6 (33.3%) · 31.3% len · 65 cands (17.0 ha) | 2/6 (33.3%) · 31.3% len · 75 cands (18.2 ha) |
| &nbsp;&nbsp;`cluj_floresti_baciu` *(dev)* | 0/11 (0.0%) · 5 cands | 1/11 (9.1%) · 7.8% len · 74 cands (16.6 ha) | 4/11 (36.4%) · 26.4% len · 126 cands (22.4 ha) |
| **Held-out (25 segs, 7.5 km)** | **0/25 (0.0%)** · 26 cands (11.6 ha) | **8/25 (32.0%)** · **27.0% len** · 102 cands (35.4 ha) | **10/25 (40.0%)** · **30.5% len** · 191 cands (45.0 ha) |
| &nbsp;&nbsp;`bekasi` *(held-out)* | 0/5 (0.0%) · 10 cands | 1/5 (20.0%) · 28.0% len · 26 cands (13.7 ha) | 1/5 (20.0%) · 28.0% len · 45 cands (15.8 ha) |
| &nbsp;&nbsp;`hcmc_thuduc` *(held-out)* | 0/20 (0.0%) · 16 cands | 7/20 (35.0%) · 26.7% len · 76 cands (21.7 ha) | 9/20 (45.0%) · 31.5% len · 146 cands (29.2 ha) |

Full report: [examples/recall_test/recall_test.md](examples/recall_test/recall_test.md) and [examples/recall_test/recall_test.json](examples/recall_test/recall_test.json).

**Caveats:** Reference positives are OSM roads added after the baseline date — **not human-verified ground truth**. A road mapped later in OSM may have existed on the ground before the baseline image (which explains why Cluj's largely pre-existing roads need `--existing-roads`), and unmatched candidates are not automatically false positives because real unmapped roads may still be absent from OSM.

Sample outputs are in [examples/](examples/).

### v0.6.0: Review-queue ranking and Overpass failure handling

**Ranking.** v0.5 found 11 of 42 later-mapped OSM road segments, but ranked by `road_score` only 4 of
them were in the top 25 candidates per corridor. v0.6 adds `priority_score`: the higher of two
within-run percentile ranks, skeleton length and low change strength
(`max(pct(skeleton_m), pct(-strength))`). The rule was chosen on the dev corridors only, and the
held-out corridors were scored once afterwards. Labels are later-mapped OSM roads, **not
human-verified**.

| Split | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Dev (17 segments) | v0.5 `road_score` | 0 | 0 | 1 | 3 | 3 |
| Dev (17 segments) | v0.6 `priority_score` | 3 | 3 | 3 | 3 | 3 |
| Held-out (25 segments) | v0.5 `road_score` | 0 | 4 | 8 | 8 | 8 |
| Held-out (25 segments) | v0.6 `priority_score` | 4 | 6 | 8 | 8 | 8 |

Top-K counts are per corridor, default mode. Held-out top-25 improved from 4 to 6 of 25 without
hurting dev, so `priority_score` is the default `recall-test` ranking; `--rank-by road_score` gives
the v0.5 ranking. The held-out gain comes from HCMC Thu Duc; Bekasi is unchanged. Ranking cannot
recover the segments the detector never proposes (14 of 17 dev, 17 of 25 held-out).
Details, rejected alternatives and the fragment-merging experiment: [docs/RANKING.md](docs/RANKING.md).

**Overpass failures.** A stress suite found that an Overpass timeout ended `run` with a traceback and
no output, and that an Overpass answer with zero roads was accepted as "no mapped roads", which
inflated one PIK 2 + Bekasi queue from 101 to 256 detections. Now:
- Failed requests are retried across all mirrors with exponential backoff (2 s, 4 s, ... capped at
  15 s) and a 15 s pause before a second pass.
- A road response with zero highway ways counts as a failed attempt and is tried on the next mirror.
  It is not cached as a valid answer, and a cached empty file from an older run is refetched.
- If every attempt fails and a cached copy of the same query exists, it is used and the run is marked
  degraded (`osm_status: degraded_stale_cache`, `degraded: true` in the summary).
- If every attempt fails and there is no cache, `run` exits with code 3 and a clear error, and writes
  no output. `--allow-empty-osm` accepts a genuinely roadless area and marks the run degraded.

## Tests

~~~bash
pip install -e '.[test]'
pytest -q
~~~

The tests cover temporal KartaView filtering (including stale pre-baseline photos), SCL and water masking, OSM road-buffer masking, linearity and parcel-edge scoring, median compositing (gap filling, all-NaN pixels, coverage), fragment merging, CLI flags, an end-to-end synthetic run, the GeoJSON output schema, the concurrent KartaView fetcher, Overpass failure handling (timeouts, retries, empty answers), priority ranking, the exporters, the triage map, the batch runner, OSM building and construction context, corridor metrics and the summary command. CI runs them on Python 3.11 to 3.13.

## Limitations

- Sentinel-2 is 10 m per pixel, so new subdivisions, cleared parcels and wide corridors are detectable, but 3-5 m alleys are not.
- SCL misses thin haze, and a median only rejects it with three or more observations. A composite can also dilute a change that completed inside its window.
- KartaView coverage is uneven. Where there is no post-baseline imagery, candidates stay at Tier 2 or 3 and the review action asks for a fresh capture.
- OSM building coverage varies a lot (1.2% of the HCMC box, 19% of Bekasi), so zero overlap often means "nothing mapped", not "no building".
- Candidates are review leads, not confirmed map edits.

## Data attribution

Contains modified Copernicus Sentinel data (2024-2026). Road data (c) OpenStreetMap contributors, ODbL. Street-level imagery (c) KartaView contributors, CC BY-SA 4.0.

See [docs/GRABMAPS_FIT.md](docs/GRABMAPS_FIT.md) for how this fits a map-making review workflow.

## License

MIT
