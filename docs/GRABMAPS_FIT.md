# How this tool fits a GrabMaps-style map-making workflow

This note uses only **public** descriptions of how GrabMaps builds maps, plus open data. It contains no internal Grab information.

## Publicly documented GrabMaps map-making stack

| Public source | What it describes |
| --- | --- |
| [How KartaCam powers GrabMaps](https://engineering.grab.com/kartacam-powers-grabmaps) (Grab Engineering, Dec 2022) | KartaCam is a low-cost, edge-AI camera deployed with driver-partners. It targets fresher imagery than traditional collection, which "typically takes months or years" to refresh. On-device models drop cloudy, rainy, indoor and blurry frames and blur faces and plates. |
| [Our Approach](https://grabmaps.grab.com/our-approach) (GrabMaps) | Community-based collection, including two-wheel partners who reach side streets and alleys. Automated image processing at scale, with AI models tuned to national differences across Southeast Asia. |
| [Mapmaking meets AI](https://www.techinasia.com/mapmaking-meets-ai-grabmaps-mapping-sea) (Tech in Asia, Jan 2025) | GrabMaps has been self-sufficient in mapping since 2022. Computer-vision models extract road markings, traffic signs, street names and signboards. KartaCam 2 captures 360-degree footage. User and driver feedback helps keep maps fresh. |
| [Mapping SEA: MapOps teams](https://grabmaps.grab.com/resources/the-unseen-heroes-of-grabmaps-meet-our-mapops-teams-across-southeast-asia) (GrabMaps) | Local MapOps teams handle hyperlocal work. Examples include mapping new Indonesian residential estates, with 39.1 km of road geometry added in one POI programme, and OSM mapathons. |
| [Road localisation in GrabMaps](https://engineering.grab.com/road-localisation-grabmaps) (Grab Engineering, Nov 2023) | Grab moved to an internally developed map delivered at high cadence, about 30 million road segments in Southeast Asia. |
| [KartaView](https://kartaview.org/landing/open-imagery) | Grab's open street-level imagery platform, CC BY-SA 4.0. This is the street-level source used here. |

## Where this CLI sits

~~~mermaid
flowchart LR
  S[Sentinel-2 change detection<br/>where did the ground change?] --> G[OSM / base-map gap check<br/>is it already mapped?]
  G --> Q[Review queue<br/>P1 / P2 / P3]
  K[KartaView street-level freshness<br/>seen after the baseline?] --> Q
  Q --> V[Human or AI feature extraction<br/>verify road / sign / POI]
  V --> M[Base-map conflation<br/>add or update geometry]
~~~

1. **Freshness and change detection.** Sentinel-2 flags *where* the surface changed between the baseline and target years. It covers whole peri-urban growth areas before any vehicle has driven the new streets.
2. **Base-map gap check.** The OSM road buffer plays the role of conflation against the current base map. Every candidate is absent from mapped roads, and dist_to_mapped_road_m shows how far it is from the network.
3. **Street-level verification.** KartaView plays the role of street-level evidence. The temporal check makes sure the evidence is newer than the baseline, so an old photo cannot "confirm" a change that happened later.
4. **Review queue.** Tiers map to review priorities:
   - **P1**: changed, unmapped, and seen in post-baseline street-level imagery. Verify and conflate.
   - **P2**: linear unmapped-road candidate with no fresh street-level imagery. Request a capture or check higher-resolution imagery.
   - **P3**: parcel clearing, earthwork or parcel edge. Watch, and re-check on the next pass.
5. **Feature extraction.** The GeoJSON polygons are areas of interest. A street-level or overhead feature-extraction step can then classify road, surface, signs and POIs inside them.

## Output fields for review queues

| Field | Use |
| --- | --- |
| review_priority | P1 / P2 / P3 queue ordering |
| review_action | suggested next step for the reviewer |
| street_level_freshness | fresh_post_baseline_capture, stale_pre_baseline_only or no_kartaview_within_radius |
| change_window | baseline, target and persistence dates that bracket the change |
| shape_class | linear_corridor, parcel_edge or parcel |
| osm_status | absent_from_osm_roads |
| kartaview_hits | photo ids, dates, distance and thumbnail URLs for side-by-side review |

## Southeast Asian dense-urban edge cases handled

- **Tropical cloud cover.** Scene-level cloud cover is not enough, so candidates are screened by local SCL cloud, shadow and cirrus over the AOI. A second, later pass must confirm the change.
- **Water and tides.** NDWI/MNDWI plus SCL water masks, dilated. SCL class 6 counts as water only when the pixel is not vegetation-like, because it over-flags dark vegetation in dense tropical cities.
- **Rapid peri-urban expansion.** New subdivisions and cleared parcels show up as parcel candidates. New graded corridors show up as linear_corridor. Parcel rims are separated out as parcel_edge so they don't flood the road queue.
- **Stale street imagery.** Photos older than the baseline are reported but never raise priority.

## What v3 adds for Southeast Asian cities

- **Cloudy passes.** --composite-scenes fills cloud and shadow gaps from neighbouring dates and reports how much it filled. In one HCMC wet-season stress test a 60-day, 6-scene composite recovered 10 of 13 candidates that a clear-target run found (the single cloudy scene found 1), but the window included that clear scene, and a 30-day composite recovered only 1. Treat it as a coverage tool to A/B test, not a proven accuracy gain.
- **One task per feature.** --merge-radius-m and merged_component_count aim to stop one site becoming several review tasks. At the 20 m default it merged nothing in the four areas tested.
- **2nd metro.** HCMC Thu Duc gave 16 candidates, 8 with a post-baseline KartaView photo nearby. None has been verified by a person, and none is a road corridor.

A sensible pilot: have reviewers label the HCMC queue, then measure precision by tier and by single versus composite before any of it feeds a production queue.

## What v4 adds

This is a proposal built on public information, not a description of internal systems.

- **Routing by lane.** `review_lane` can feed different queues: road candidates to road editing, construction churn to a periodic batch check, building churn to footprint maintenance.
- **Pilot selection.** `summary` puts road density, street-level freshness, building coverage and queue size side by side. On public data, fresh KartaView covers 0.0% to 5.7% of drivable road in the four boxes. Internal imagery could look completely different; the same metric run on it would be the useful comparison.
- **What to swap in.** The context layer takes any building and construction polygons in Overpass JSON shape, so an internal base map could replace public OSM to ask "is this already in our map?".
- **What it did not show.** Building context moved no candidate in these corridors. Do not budget review-time savings from it without a labelled sample.

## Suggested PM workflow

1. Pick a growth corridor bbox and run: open-map-change run --name AOI --bbox ... --baseline-year 2024 --target-year 2026 --out-dir outputs/AOI
2. Run `open-map-change report` for a browsable map, or `export --format csv` / `maproulette` for a ranked review queue. `export --format eval` feeds dynamic-world-map-eval once reviewers have labelled ground truth.
3. For P1, open the linked KartaView thumbnails and confirm the change. For P2, decide whether to request a street-level capture.
4. Track queue metrics over time: candidates per km2, the P1 share, the share with fresh street-level imagery, and reviewer precision on a sampled subset.
5. Re-run quarterly. The persistence pass and change_window show whether a candidate is stable.

## Caveats

- 10 m Sentinel-2 pixels miss narrow alleys, which matter for two-wheel routing.
- KartaView coverage and freshness vary by city. In the Cluj-Napoca test, the newest photo predates the baseline, so no candidate could reach P1.
- OSM stands in for the base map here. The same buffer logic applies to any road network exported as OSM-style ways.


## v0.5.0: Missing-road recall & MapOps triage tradeoffs

- **Baseline-dated road diffing is mandatory for evaluation and backfills.** Masking against a live/current road snapshot hides every road that was mapped between baseline and target. Defaulting to the baseline-date OSM snapshot (with `--current-osm` for live production gap-finding) keeps historical replay honest.
- **Two distinct MapOps problems need two branches:**
  1. *Newly built / paved roads* (`linear_change`, on by default): directional line-ridge detection on multi-temporal Sentinel-2 change + baseline-road connectivity lifts held-out segment recall from **0/25 to 8/25 (32.0%, 27.0% length-weighted)** at 102 candidates (35.4 ha) across Bekasi and HCMC Thu Duc.
  2. *Already-existing but unmapped roads* (`--existing-roads`, opt-in): persistent target-image `-NDVI` ridges lift held-out recall to **10/25 (40.0%, 30.5% length-weighted)** and Cluj dev recall from 1/11 to 4/11, at roughly 1.6x–1.9x candidate volume. For GrabMaps, street-level KartaCam/GPS traces or sub-metre imagery remain the higher-precision source for legacy unmapped streets.
- **Sentinel-1 RTC (`--s1-rtc`):** single-pass 10 m SAR carries too much speckle to detect 5–10 m residential streets standalone, so it is kept as an optional cloud-proof corroboration field (`s1_corroborated`) rather than a primary trigger.
- **Ranking caveat:** `road_score` currently weights geometry + baseline connectivity more than spectral change strength, so top-25-per-corridor recall (4/25 held-out) lags full-queue recall (8/25). Blending change strength into `road_score` and validating on human-verified road labels is the next step.

## v0.6.0: review-queue budget and Overpass resilience

- **Budget framing.** MapOps review capacity is finite, so the useful question is how many missing roads are in the first K candidates a reviewer opens, not only how many are in the full queue. Assumption: a reviewer works a corridor queue top-down and stops at a budget such as 10 or 25 candidates. Public Grab material describes high-confidence detections being ingested automatically and lower-confidence ones going to manual review; the actual queue sizes, budgets and routing rules are not public, so the K values here are illustrative.
- **What changed.** `priority_score` (max of the within-run percentile ranks of skeleton length and low change strength) is now the default top-K ranking. Against later-mapped OSM roads (not human-verified), held-out top-25 per corridor goes from 4/25 to 6/25 and top-10 from 0/25 to 4/25; dev top-25 goes from 0/17 to 3/17. See [RANKING.md](RANKING.md).
- **Where it does not help.** Bekasi stays at 1/5 in the top 25. Most reference segments are never proposed, so queue ordering cannot fix recall on its own. Before using this ordering for real review, it needs human labels, ideally from a small road-focused review.
- **Operational safety.** Assumption: a silent OSM outage is worse than a failed run, because an empty road layer makes every mapped road look new and floods the review queue. v0.6 retries Overpass with backoff across mirrors, treats an empty road answer as a failure, falls back to a cached copy marked `degraded`, and otherwise stops with exit code 3 instead of writing a misleading queue. A downstream gate can treat exit code 3 or `degraded: true` as "do not promote".
