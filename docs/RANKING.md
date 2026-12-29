# Review-queue ranking (v0.6.0)

## Why ranking matters

v0.5.0 raised missing-road recall from 0/42 to 11/42 later-mapped OSM road segments, but it produced
241 candidates. A reviewer with a fixed budget only sees the top of the queue. Ranked by the v0.5
`road_score`, the top 25 candidates per corridor contained only 4 of the 42 segments (dev 0/17,
held-out 4/25).

**Labels:** the positives are drivable OSM road segments added after the 2024 baseline. They are
**not human-verified ground truth**, and a road mapped later may already have existed on the ground
at baseline. Treat every number here as agreement with later OSM mapping, not accuracy.

## Protocol

- Dev (rule selection only): `pik2_pinned`, `cluj_floresti_baciu` (17 segments, 139 candidates).
- Held-out (evaluated once, after the rule was frozen): `bekasi`, `hcmc_thuduc` (25 segments, 102 candidates).
- Top-K is per corridor. A segment counts as hit when at least 25% of its pixels (and at least 3)
  lie within 10 m of a candidate, the same rule as `recall-test`.
- Default mode `v05_linear_roads` unless stated.

## What was tried on dev

| Approach | Dev result | Decision |
| --- | --- | --- |
| v0.5 `road_score` | top-10 0/17, top-25 0/17, top-50 1/17, top-100 3/17 | baseline |
| Regularised logistic regression on 11 percentile features, leave-one-corridor-out within dev | top-10 0/17, top-25 1-2/17, top-50 3/17; gave `road_score` and ridge response negative weights | rejected: does not generalise with about 3 detectable dev positives |
| Single features | skeleton length, area and low solidity find the PIK 2 hits but not the Cluj hit; ring contrast, persistence and low strength find Cluj but not PIK 2 | combine cues |
| 754 simple rules (1-3 features, mean or max of percentile ranks) | 21 rules put all 3 detectable dev segments in the top 10 of their corridor | shortlist |
| Leave-one-dev-corridor-out over those rules | rules tied on one dev corridor spread widely on the other (for example, 187 rules tied on Cluj gave PIK 2 top-10 anywhere from 0 to 2) | dev cannot separate the tied rules reliably |

Selection among the 21 tied rules, fixed before looking at held-out: prefer a two-feature rule
(simpler), then the rule whose worst dev corridor needs the smallest K to recover every detectable
segment. That picked **max(percentile of skeleton length, percentile of low change strength)**,
worst-corridor depth 8. The best three-feature rules reached depth 7 but add a feature.

Held-out was then evaluated once for this rule and the v0.5 baseline.

## Result

Segments hit within the top K candidates per corridor.

| Split | Ranking | Top-10 | Top-25 | Top-50 | Top-100 | Full queue |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Dev (17) | v0.5 `road_score` | 0 | 0 | 1 | 3 | 3 |
| Dev (17) | v0.6 `priority_score` | **3** | **3** | **3** | 3 | 3 |
| Held-out (25) | v0.5 `road_score` | 0 | 4 | 8 | 8 | 8 |
| Held-out (25) | v0.6 `priority_score` | **4** | **6** | 8 | 8 | 8 |
| All (42) | v0.5 `road_score` | 0 | 4 | 9 | 11 | 11 |
| All (42) | v0.6 `priority_score` | **7** | **9** | **11** | 11 | 11 |

Per held-out corridor, default mode: Bekasi is unchanged (top-25 1/5 both rankings; its single
detectable segment is not near the top under either). HCMC Thu Duc top-10 goes 0 to 4/20 and
top-25 goes 3 to 5/20.

With `--existing-roads`: held-out top-25 goes 3/25 to 4/25, dev top-25 goes 0/17 to 4/17.

Because held-out top-25 improved (4 to 6 of 25) and dev did not get worse, `priority_score` is the
default ranking for `recall-test` top-K. `--rank-by road_score` reproduces the v0.5 ranking.
`road_score` is still written on every candidate.

## The rule

`priority_score` = max(percentile rank of `skeleton_m`, percentile rank of `-``strength`), in [0, 1],
computed within one run's candidates. `priority_rank` is the position by `priority_score`
(ties broken by `road_score`, then `score`).

- Long candidates are more likely to cover a road segment.
- Later-mapped roads are often faint traces, while the strongest spectral changes tend to be parcel
  clearing and earthworks. Low strength is therefore a useful cue here, which is counter-intuitive
  and may not hold for other label sets.
- Percentiles are relative to one run, so scores compare candidates within a run, not across runs.

The existing candidate `rank` and `id` order (tier, then `score`) and the review-queue export order
are unchanged, so ids stay stable. The CSV export now includes `priority_score`, `priority_rank`
and `road_score`, so a queue can be sorted by `priority_rank`.

## Fragment merging

Merging collinear linear candidates separated by gaps of 30, 60, 100 or 150 m (within 35 degrees)
was tried on dev. It reduced dev candidates from 139 to 135, 130, 121 and 117, but full-queue recall
stayed at 3/17 and top-10/top-25 recall never beat the unmerged `priority_score` ranking
(3/17). Mean-based rules got worse at top-10 after merging. Merging was not shipped, and it was not
evaluated on held-out because dev gave no reason to adopt it.

## Limits

- Only 3 of 17 dev segments and 8 of 25 held-out segments are detected at all, so ranking can only
  reorder those. Most misses are roads the detector never proposes.
- Held-out gain is 2 segments at top-25 and comes from one corridor (HCMC Thu Duc).
- No human labels were used.
