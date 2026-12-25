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
