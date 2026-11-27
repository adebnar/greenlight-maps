# Organic Maps Traffic — design

## Intent and why

Add live traffic to car navigation in a fork of [Organic Maps](https://github.com/organicmaps/organicmaps): jams and closures shown on the map and on the route line, and used for routing and ETA. It has to feel like Organic Maps — private, offline-first, simple, light on battery — because the aim is to offer it back upstream later. Missing traffic is the most-cited reason people stay on Google Maps (upstream issue #1160, open since 2021).

Requirements: fork now, offer to the community later; include crowdsourced speeds from users; users can turn it on and off easily; collect the minimum needed to provide traffic data; all anonymised, ideally with no identifiable information.

## Goals

- Traffic layer and traffic-aware car routing/ETA working in the fork, fed by a server we run.
- Open government feeds as the base data; crowdsourced reports refine them.
- Crowd reporting that sends nothing on a normal drive and never sends anything that identifies a person or device.
- Changes small and clean enough to propose upstream.

## Non-goals

- Commercial traffic providers (TomTom, Google, HERE).
- On-device decoding of traffic feeds (TraFF/OpenLR on the phone).
- Typical-speed profiles baked into map files for offline ETAs — a good later project, not this one.
- Worldwide coverage on day one. Start with one region.
- Pedestrian, cycling, transit routing.
- Fixing the missing turn/traffic-light penalties in ETA (#1845). Related, separate.

## Anti-goals (a failure even if it works)

- Any stable identifier: account, device ID, install ID, advertising ID, long-lived token.
- Raw coordinates or GPS traces leaving the phone.
- Collection in the background or outside active car navigation.
- Traffic or sharing switched on by default.
- The app working worse offline, or nagging when there is no network.
- Third-party SDKs or analytics.

## Constraints

- **What exists upstream** (verified 2026-11-27 on `master`):
  - `libs/traffic/` — `TrafficInfo` downloads one file per map region. Keys = road segments `(feature id, segment index, direction)`; values = a `SpeedGroup` each: G0–G5 (share of free-flow speed, thresholds 8/16/33/58/83 %), `TempBlock` (closed), `Unknown`. Keys come from a `traffic` section in the map file or, failing that, `<base>/<version>/<region>.traffic.keys`; values from `<base>/<version>/<region>.traffic`, with ETag.
  - `libs/map/traffic_manager.cpp` — polls every minute for regions in view and along the route, caches up to 64 MB, exposes states (`Enabled`, `WaitingData`, `Outdated`, `NoData`, `NetworkError`, …).
  - `libs/routing/edge_estimator.cpp` — car routing multiplies segment cost by a factor from the speed group; closed segments are impassable. `RoutingSession` rebuilds the route when traffic changes.
  - Drape renders traffic on roads and on the route line (`FillTrafficForRendering`).
  - Switched off in three places: `TRAFFIC_DATA_BASE_URL ""` in `private.h`; `framework.cpp` ~438–441 (enable calls commented, "uncomment when we will integrate a traffic provider"); `index_router.cpp` ~159–162 (`CreateTrafficStash` returns null).
  - Android (`sdk/maplayer/traffic/`, `Mode.TRAFFIC`) and iOS (`MWMMapOverlayManager`) hooks remain; the button is hidden.
  - `tools/openlr/` — a decoder that matches OpenLR locations to map segments. Server-side building block.
  - `libs/tracking/` — legacy probe upload: raw GPS points over a socket with a client ID. **Not reused**; it is the opposite of the privacy goal.
- Traffic files are tied to a map version. The server must publish for every map version it supports.
- Upstream's lead maintainer wants a server that pre-processes data (phones must not hit public APIs), an efficient format, alternate routes kept, user-reported closures eventually (#1160). Open bug #13741: a traffic-triggered rebuild forgets the chosen alternative route.
- First region: **USA, starting with Minnesota**. MnDOT publishes open files at `https://data.dot.state.mn.us/iris_xml/` (checked 2026-11-27): `stat_sample.xml.gz` — measured speed, flow and occupancy per freeway station every 30 seconds; `metro_config.xml.gz` — each station's lat/lon, route, direction and speed limit; `incident.xml.gz` — active incidents with lat/lon, road, direction and impact. This is measured speed, better than most European feeds, but it covers Twin Cities metro freeways only. Statewide closures and roadworks (511 / work-zone feeds) and the reuse terms for all of these are **not yet checked**.
- Locations in the MnDOT files are points with a route and direction, not OpenLR. The matcher snaps stations to map segments once per map version and spreads each station's speed along its stretch of road; `tools/openlr` is at most a source of helper code.
- Licence: app code Apache-2.0 like upstream; our server code the same. Each feed's licence must allow redistribution.

## Approaches

**Getting traffic onto the phone**

| | Trade-off | |
|---|---|---|
| Server matches feeds to map segments; phone downloads small per-region files (legacy design) | Phone stays simple and cheap; nothing about the user leaves the device. Server must match per map version. | **Chosen** |
| Phone decodes TraFF/OpenLR itself (mvglasow's fork) | Map-independent, works with local sources. Decoding takes minutes for long stretches by its author's own measurements; battery cost. | Rejected |
| Commercial API with the user's key | Best coverage. Proprietary, sends position to a third party. | Rejected |

**Collecting speeds from users**

| | Trade-off | |
|---|---|---|
| A. Raw GPS traces, cleaned server-side | Richest data; anonymity depends on trusting the operator. | Rejected |
| B. Per-road reports for every segment driven | No coordinates or IDs, but a steady stream describing each trip. | Rejected |
| C. Per-road reports only when the road isn't normal | Normal drives send nothing. Less data for future typical-speed profiles. | **Chosen** |

## Design

### Shape

```
open feeds ──► ingest ──► matcher (per map version) ──┐
                                                       ├─► aggregator ──► static files on CDN ──► app
phones (opt-in, anomalies only) ──► report endpoint ───┘       <ver>/<region>.traffic(.keys)
```

Three projects, built in order. Each gets its own plan.

### Project 1 — fork, and traffic working end to end on test data

- Fork upstream. Working name "Organic Maps Traffic"; public name, app ID and hosting are open (see Open questions). Development uses debug builds.
- Turn the three switches back on. Make the traffic base URL a build-time default plus a developer setting, so a local server can be used.
- Keep using upstream's map files unchanged. They have no `traffic` section, so the app fetches `.keys` from our server — no map regeneration.
- A small tool (C++, in the fork, reusing `TrafficInfo::ExtractTrafficKeys` / `SerializeTrafficKeys` / `SerializeTrafficValues`) that takes a map file plus a list of "this road: this speed group" and writes `.traffic.keys` and `.traffic`. Serve them from a static folder.
- Re-expose the traffic layer toggle. Platforms: Android and the Qt desktop app first; iOS must keep compiling and its existing hooks keep working, polish later. (Android is the primary target.)
- Traffic stays off by default. When on with no network or no data for a region: quiet state on the layer button, no dialogs, routing falls back to normal.
- Fix #13741 in the fork (remove the `ClearState` call in `RebuildRouteOnTrafficUpdate`, add the regression test) — it bites as soon as traffic is live.
- Add a provenance flag per entry to the file format now (official feed vs crowd), so later projects can treat them differently without another format change. No one uses the old format, so it can change freely. (My call.)
- Measure before going further: download size per region per minute, battery and data over an hour of navigation, reroute behaviour when a jam appears and clears. The legacy values file carries one value for every key, mostly `Unknown`; if sizes are poor, switch to a sparse format (only non-normal segments). This is also the "efficient format" upstream asked for.

**Done when:** on a phone, a hand-made jam and a hand-made closure show on the map and route line, change the ETA, and cause a reroute; turning the layer off stops all traffic requests.

### Project 2 — server from open feeds

- Ingest MnDOT's station speeds and incidents (above) → per-station speed ÷ that station's speed limit → speed group; incidents → slowdown or closure by their `impact`. Keep the ingest pluggable: the next US states and any DATEX II/TraFF source should be new adapters, not rewrites.
- Matcher: C++ tool built from the fork (it must read map files). For each supported map version it snaps every station to the right carriageway by position, route and direction, and assigns the segments between neighbouring stations on a corridor.
- Publish static files per `<map version>/<region>` every minute to object storage behind a CDN. No per-user requests reach an application server.
- Support the current map version and the previous few (number left to the builder; state it in the app's "traffic unavailable, update maps" message, which the `ExpiredData` state already covers).
- Privacy: the CDN sees which regions an IP downloads, exactly as map downloads do today. Access logs off or minimal.

**Done when:** Twin Cities freeway speeds and incidents from MnDOT appear in the app within about two minutes of the feed, for the current map version.

### Project 3 — crowdsourced reports (approach C)

**When the phone watches.** Only during active car navigation, with "Share anonymous speeds" on. The route is known, so the phone already knows which segment it is on (`RoutingSession::MatchLocationToRoute`).

**What it compares.** For each stretch of one road (a run of consecutive segments on one feature, long enough to be meaningful — a few hundred metres, exact rule left to the builder) it computes observed speed ÷ the map's free-flow speed for that road → a speed group, and compares it with what the downloaded traffic file says.

**When it reports.**
- Road shows normal/unknown and you are driving normally → **nothing sent.**
- You are clearly slower than free flow (two or more groups worse, sustained) → report.
- Road shows a slowdown → report what you observe, whether it confirms the slowdown or shows it has cleared. (Refinement of C, my call: without confirmations a real jam would expire and flap. Still nothing is sent on normal roads.)
- Crowd reports never mark a road closed, and never reopen a closure that came from an official feed.

**What a report contains — the whole of it:**

| Field | Example | Why |
|---|---|---|
| region + map version | `US_Minnesota_Minneapolis`, `261115` | segment IDs only mean something within these |
| feature id, first/last segment index, direction | `48213, 4–9, forward` | which stretch of road |
| observed speed group | `G1` | how slow |
| time, rounded to 5 minutes | `17:35` | when |

No coordinates, no speed in km/h, no heading, no route, no destination, no device or app-install identifier, no account.

**Protections.**
- No reports within a set distance of the route's start or destination (known in advance, so no delay is needed), and none on residential/service/living-street/track roads. Default distance 1 km — my call.
- Each report is its own HTTPS request, sent after a random delay of up to a minute, in shuffled order, with no cookies and a generic user agent.
- Skipped when GPS accuracy is poor, when off-route, or when stationary off the carriageway (fuel stops, parking).
- Nothing is queued across app restarts; unsent reports are dropped when navigation ends.

**Server side.**
- Endpoint accepts a report, validates it against the keys for that region/version, drops it into a 5-minute bin per stretch. No request logs. IPs are used only for in-memory rate limiting, as a salted hash with a salt that rotates daily and is never written to disk.
- A crowd-derived state is published only when at least *k* reports from different sources agree within the window (default k = 3, configurable). It expires 15 minutes after the last confirming report.
- "Different sources" is judged by the same in-memory salted IP hash used for rate limiting — there is nothing else to judge by. So the hash is used for two things (rate limit, counting distinct senders per stretch per window), lives only in memory, and is discarded with the window. Several users behind one carrier NAT count as one; accepted. (My call.)
- Feed data and crowd data merge per stretch: official closure wins; otherwise the most recent agreeing evidence.
- Crowd data colours the map and feeds routing and ETA the same as feed data once it passes the threshold. To stop flapping, a traffic update only replaces the active route when the new one saves a meaningful amount of time (default 3 minutes or 10 %, whichever is larger) or the current one is closed — this damping applies to all traffic, not just crowd data. (My call.)
- Server and aggregation code are open source; the privacy rules above are written into a public document so they can be checked against the code.

**The switch.** In the map-layers sheet, under the traffic layer: "Share anonymous speeds", off by default. You can receive without sharing. You cannot share without receiving: the phone needs the traffic file to know what is "not normal", so the sharing switch is only available while traffic is on, and turning traffic off turns sharing off. (My call.) First time it is turned on, one short screen says exactly what is sent (the table above) and what is not. A small indicator during navigation shows when sharing is on; tapping it turns it off. Also listed in Settings → Privacy.

**Done when:** with sharing on, a normal drive produces zero requests to the report endpoint (verified by packet capture); a simulated jam produces reports containing only the fields above; three simulated phones raise a jam on the map and it clears after they pass at speed.

## Known limits, stated plainly

- **Faking.** With no identifiers, someone can fake a jam from several IPs. The threshold, rate limits and "crowd can't close roads" bound the damage. The real fix is anonymous one-time tokens (Privacy Pass style) — later.
- **IP addresses.** The report endpoint sees the sender's IP for the life of the request even though it stores nothing. A relay (Oblivious HTTP) so the server never sees it is a later hardening step; the report format doesn't change.
- **Linkability.** Several reports along one jammed road at the same time can be guessed to be one car. That reveals "a car was in this jam on a main road" and nothing else, because trip ends and minor roads are excluded.
- **Cold start.** A fork has few drivers; k = 3 will rarely be met at first. Feeds carry the product until there are enough users. Don't lower k to compensate without thinking about the faking risk.
- **Coverage.** Only regions with a usable open feed get base data.

## Keeping it offerable upstream (my calls)

- Project 1 (re-enable, #13741 fix, format, toggle) is the first thing offered upstream, as small separate commits in upstream's style.
- Crowd reporting is an isolated module with a compile-time switch and a configurable endpoint, so upstream can take traffic display without it, or point it at their own server.
- No server address is hard-wired outside one build setting.

## Left to the builder

Server language and hosting (matcher must be C++); file format changes if measurements call for them; exact stretch length, thresholds and timers (defaults above); number of map versions supported; iOS UI polish; test strategy beyond the "done when" checks.

## Decisions (2026-11-27)

- Design approved.
- Public release: in scope ("yes"). It is a fourth project after the three above: store listing and signing, named operator and privacy policy, hosting, tracking upstream map releases.
- First region: USA, Minnesota first.
- Fork: `greenlight-maps` on GitHub; app ID `app.greenlightmaps`.

## Still to check

- Reuse terms for MnDOT's data, and a statewide closures/roadworks source.
