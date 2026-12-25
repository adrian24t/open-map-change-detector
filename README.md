# open-map-change-detector

Find road and land-surface changes that are **missing from OpenStreetMap**, for any bounding box, using only open data:

| Source | Role | Licence |
| --- | --- | --- |
| Copernicus Sentinel-2 L2A, via Element84 Earth Search STAC + sentinel-cogs | multi-temporal overhead change | Copernicus Sentinel data, free and open |
| OpenStreetMap via Overpass (mirror fallback + cache) | baseline road network to diff against | ODbL |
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
  H --> I[components + shape scoring<br/>linear_corridor / parcel_edge / parcel]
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

Useful options: --road-buffer 20, --kv-radius 150, --min-area 1500, --z-thr 2.5, --months 6-9 (season window), --no-persist, --no-kartaview, --refresh, --cache-dir. To reproduce a specific scene set, pin scenes with --baseline-scene, --target-scene and --persistence-scene.

Outputs in --out-dir:

- <name>_candidates.geojson: candidate polygons plus centroid points, with tier, shape class, spectral deltas, distance to mapped road, KartaView hits tagged post_baseline / stale_pre_baseline, review_priority, review_action and street_level_freshness.
- <name>_summary.json: scenes and dates, parameters, counts, ablation by stage, and all candidates.
- <name>_diagnostic.png: baseline RGB, target RGB, and an overlay of OSM roads, unmapped change and candidates coloured by tier.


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

Sample outputs are in [examples/](examples/).

## Tests

~~~bash
pip install -e '.[test]'
pytest -q
~~~

The tests cover temporal KartaView filtering (including stale pre-baseline photos), SCL and water masking, OSM road-buffer masking, linearity and parcel-edge scoring, an end-to-end synthetic run, the GeoJSON output schema, the concurrent KartaView fetcher, Overpass failure handling, the exporters, the triage map and the batch runner. CI runs them on Python 3.11 to 3.13.

## Limitations

- Sentinel-2 is 10 m per pixel, so new subdivisions, cleared parcels and wide corridors are detectable, but 3-5 m alleys are not.
- KartaView coverage is uneven. Where there is no post-baseline imagery, candidates stay at Tier 2 or 3 and the review action asks for a fresh capture.
- Candidates are review leads, not confirmed map edits.

## Data attribution

Contains modified Copernicus Sentinel data (2024-2026). Road data (c) OpenStreetMap contributors, ODbL. Street-level imagery (c) KartaView contributors, CC BY-SA 4.0.

See [docs/GRABMAPS_FIT.md](docs/GRABMAPS_FIT.md) for how this fits a map-making review workflow.

## License

MIT
