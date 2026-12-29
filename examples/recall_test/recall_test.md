# Missing-Road Recall Test

Generated: 2026-12-29 20:09

## Caveats

- Reference positives are drivable OSM roads added after the baseline date; they are NOT human-verified ground truth.
- A road added to OSM after the baseline date may have already existed on the ground before the baseline image (late mapping rather than new construction).
- Candidate counts and flagged area (ha) measure review-workload / precision tradeoff, not exact precision, because real unmapped roads may still be absent from current OSM.

## Aggregate: All Corridors

| Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates (Road) | Area (ha) | Hits/100 Cands | Top-25/corridor Seg Recall |
|---|---:|---:|---:|---:|---:|---:|---:|
| `v04_current_osm` | 0/42 (0.0%) | 0.0% (0/12620 m) | 0.0% | 37 (5) | 17.0 | 0.0 | 0/42 (0.0%) |
| `v04_baseline_osm` | 0/42 (0.0%) | 0.0% (0/12620 m) | 1.0% | 39 (5) | 19.7 | 0.0 | 0/42 (0.0%) |
| `v05_base_only` | 2/42 (4.8%) | 3.6% (460/12620 m) | 5.1% | 67 (11) | 38.8 | 3.0 | 2/42 (4.8%) |
| `v05_linear_roads` | 11/42 (26.2%) | 22.3% (2810/12620 m) | 12.5% | 241 (185) | 69.0 | 4.6 | 9/42 (21.4%) |
| `v05_with_existing_roads` | 16/42 (38.1%) | 29.5% (3720/12620 m) | 16.1% | 392 (336) | 85.6 | 4.1 | 8/42 (19.1%) |

## Aggregate: Dev (Tuning) Corridors

| Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates (Road) | Area (ha) | Hits/100 Cands | Top-25/corridor Seg Recall |
|---|---:|---:|---:|---:|---:|---:|---:|
| `v04_current_osm` | 0/17 (0.0%) | 0.0% (0/5110 m) | 0.0% | 11 (3) | 5.5 | 0.0 | 0/17 (0.0%) |
| `v04_baseline_osm` | 0/17 (0.0%) | 0.0% (0/5110 m) | 0.0% | 12 (3) | 5.7 | 0.0 | 0/17 (0.0%) |
| `v05_base_only` | 1/17 (5.9%) | 6.9% (350/5110 m) | 5.0% | 29 (7) | 15.6 | 3.5 | 1/17 (5.9%) |
| `v05_linear_roads` | 3/17 (17.6%) | 15.3% (780/5110 m) | 9.5% | 139 (117) | 33.6 | 2.2 | 3/17 (17.6%) |
| `v05_with_existing_roads` | 6/17 (35.3%) | 28.0% (1430/5110 m) | 16.2% | 201 (179) | 40.6 | 3.0 | 4/17 (23.5%) |

## Aggregate: Held-Out (Evaluation) Corridors

| Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates (Road) | Area (ha) | Hits/100 Cands | Top-25/corridor Seg Recall |
|---|---:|---:|---:|---:|---:|---:|---:|
| `v04_current_osm` | 0/25 (0.0%) | 0.0% (0/7510 m) | 0.0% | 26 (2) | 11.6 | 0.0 | 0/25 (0.0%) |
| `v04_baseline_osm` | 0/25 (0.0%) | 0.0% (0/7510 m) | 1.7% | 27 (2) | 14.0 | 0.0 | 0/25 (0.0%) |
| `v05_base_only` | 1/25 (4.0%) | 1.5% (110/7510 m) | 5.2% | 38 (4) | 23.2 | 2.6 | 1/25 (4.0%) |
| `v05_linear_roads` | 8/25 (32.0%) | 27.0% (2030/7510 m) | 14.5% | 102 (68) | 35.4 | 7.8 | 6/25 (24.0%) |
| `v05_with_existing_roads` | 10/25 (40.0%) | 30.5% (2290/7510 m) | 16.0% | 191 (157) | 45.0 | 5.2 | 4/25 (16.0%) |

## Review-Queue Top-K Recall (segments hit within the first K candidates per corridor)

Ranked by `priority_score` (v0.6 default) and, for comparison, by v0.5 `road_score`. Labels are later-mapped OSM roads, not human-verified.

### All Corridors

| Mode | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
|---|---|---:|---:|---:|---:|---:|
| `v04_current_osm` | priority_score | 0/42 | 0/42 | 0/42 | 0/42 | 0/42 |
| `v04_current_osm` | road_score (v0.5) | 0/42 | 0/42 | 0/42 | 0/42 | 0/42 |
| `v04_baseline_osm` | priority_score | 0/42 | 0/42 | 0/42 | 0/42 | 0/42 |
| `v04_baseline_osm` | road_score (v0.5) | 0/42 | 0/42 | 0/42 | 0/42 | 0/42 |
| `v05_base_only` | priority_score | 2/42 | 2/42 | 2/42 | 2/42 | 2/42 |
| `v05_base_only` | road_score (v0.5) | 2/42 | 2/42 | 2/42 | 2/42 | 2/42 |
| `v05_linear_roads` | priority_score | 7/42 | 9/42 | 11/42 | 11/42 | 11/42 |
| `v05_linear_roads` | road_score (v0.5) | 0/42 | 4/42 | 9/42 | 11/42 | 11/42 |
| `v05_with_existing_roads` | priority_score | 7/42 | 8/42 | 11/42 | 16/42 | 16/42 |
| `v05_with_existing_roads` | road_score (v0.5) | 0/42 | 3/42 | 5/42 | 12/42 | 16/42 |

### Dev (Tuning) Corridors

| Mode | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
|---|---|---:|---:|---:|---:|---:|
| `v04_current_osm` | priority_score | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 |
| `v04_current_osm` | road_score (v0.5) | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 |
| `v04_baseline_osm` | priority_score | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 |
| `v04_baseline_osm` | road_score (v0.5) | 0/17 | 0/17 | 0/17 | 0/17 | 0/17 |
| `v05_base_only` | priority_score | 1/17 | 1/17 | 1/17 | 1/17 | 1/17 |
| `v05_base_only` | road_score (v0.5) | 1/17 | 1/17 | 1/17 | 1/17 | 1/17 |
| `v05_linear_roads` | priority_score | 3/17 | 3/17 | 3/17 | 3/17 | 3/17 |
| `v05_linear_roads` | road_score (v0.5) | 0/17 | 0/17 | 1/17 | 3/17 | 3/17 |
| `v05_with_existing_roads` | priority_score | 4/17 | 4/17 | 4/17 | 6/17 | 6/17 |
| `v05_with_existing_roads` | road_score (v0.5) | 0/17 | 0/17 | 1/17 | 4/17 | 6/17 |

### Held-Out (Evaluation) Corridors

| Mode | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
|---|---|---:|---:|---:|---:|---:|
| `v04_current_osm` | priority_score | 0/25 | 0/25 | 0/25 | 0/25 | 0/25 |
| `v04_current_osm` | road_score (v0.5) | 0/25 | 0/25 | 0/25 | 0/25 | 0/25 |
| `v04_baseline_osm` | priority_score | 0/25 | 0/25 | 0/25 | 0/25 | 0/25 |
| `v04_baseline_osm` | road_score (v0.5) | 0/25 | 0/25 | 0/25 | 0/25 | 0/25 |
| `v05_base_only` | priority_score | 1/25 | 1/25 | 1/25 | 1/25 | 1/25 |
| `v05_base_only` | road_score (v0.5) | 1/25 | 1/25 | 1/25 | 1/25 | 1/25 |
| `v05_linear_roads` | priority_score | 4/25 | 6/25 | 8/25 | 8/25 | 8/25 |
| `v05_linear_roads` | road_score (v0.5) | 0/25 | 4/25 | 8/25 | 8/25 | 8/25 |
| `v05_with_existing_roads` | priority_score | 3/25 | 4/25 | 7/25 | 10/25 | 10/25 |
| `v05_with_existing_roads` | road_score (v0.5) | 0/25 | 3/25 | 4/25 | 8/25 | 10/25 |

## Per-Corridor Breakdown

| Corridor | Split | Mode | Seg Recall | Length-Weighted Recall | Px@10m | Candidates | Area (ha) |
|---|---|---|---:|---:|---:|---:|---:|
| `pik2_pinned` | dev | `v04_current_osm` | 0/6 (0.0%) | 0.0% | 0.0% | 6 | 3.8 |
| `pik2_pinned` | dev | `v04_baseline_osm` | 0/6 (0.0%) | 0.0% | 0.0% | 6 | 3.8 |
| `pik2_pinned` | dev | `v05_base_only` | 1/6 (16.7%) | 21.5% | 14.8% | 9 | 7.5 |
| `pik2_pinned` | dev | `v05_linear_roads` | 2/6 (33.3%) | 31.3% | 19.0% | 65 | 17.0 |
| `pik2_pinned` | dev | `v05_with_existing_roads` | 2/6 (33.3%) | 31.3% | 19.0% | 75 | 18.2 |
| `cluj_floresti_baciu` | dev | `v04_current_osm` | 0/11 (0.0%) | 0.0% | 0.0% | 5 | 1.6 |
| `cluj_floresti_baciu` | dev | `v04_baseline_osm` | 0/11 (0.0%) | 0.0% | 0.0% | 6 | 1.9 |
| `cluj_floresti_baciu` | dev | `v05_base_only` | 0/11 (0.0%) | 0.0% | 0.2% | 20 | 8.1 |
| `cluj_floresti_baciu` | dev | `v05_linear_roads` | 1/11 (9.1%) | 7.8% | 4.9% | 74 | 16.6 |
| `cluj_floresti_baciu` | dev | `v05_with_existing_roads` | 4/11 (36.4%) | 26.4% | 14.8% | 126 | 22.4 |
| `bekasi` | held_out | `v04_current_osm` | 0/5 (0.0%) | 0.0% | 0.0% | 10 | 4.1 |
| `bekasi` | held_out | `v04_baseline_osm` | 0/5 (0.0%) | 0.0% | 2.2% | 10 | 6.0 |
| `bekasi` | held_out | `v05_base_only` | 0/5 (0.0%) | 0.0% | 5.7% | 11 | 10.7 |
| `bekasi` | held_out | `v05_linear_roads` | 1/5 (20.0%) | 28.0% | 9.8% | 26 | 13.7 |
| `bekasi` | held_out | `v05_with_existing_roads` | 1/5 (20.0%) | 28.0% | 9.8% | 45 | 15.8 |
| `hcmc_thuduc` | held_out | `v04_current_osm` | 0/20 (0.0%) | 0.0% | 0.0% | 16 | 7.5 |
| `hcmc_thuduc` | held_out | `v04_baseline_osm` | 0/20 (0.0%) | 0.0% | 1.5% | 17 | 8.1 |
| `hcmc_thuduc` | held_out | `v05_base_only` | 1/20 (5.0%) | 2.0% | 5.0% | 27 | 12.5 |
| `hcmc_thuduc` | held_out | `v05_linear_roads` | 7/20 (35.0%) | 26.7% | 16.6% | 76 | 21.7 |
| `hcmc_thuduc` | held_out | `v05_with_existing_roads` | 9/20 (45.0%) | 31.5% | 18.7% | 146 | 29.2 |
