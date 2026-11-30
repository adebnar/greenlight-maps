# Traffic server

The traffic server turns an open traffic feed into the static files the app downloads
(see [TRAFFIC.md](TRAFFIC.md)). It receives nothing from the app: any web server that serves a
directory can be the traffic server, and what it publishes is the same for everybody.

The first feed is the Minnesota Department of Transportation's (MnDOT) detector data,
`https://data.dot.state.mn.us/iris_xml/`: the speed at about 1,900 stations on the freeways and
main highways of Minnesota, every 30 seconds.

## The parts

| Step | When | Tool | Input | Output |
| --- | --- | --- | --- | --- |
| Export the roads | once per map file | `traffic_tool --dump_roads` (C++) | `<Region>.mwm` | `<Region>.roads.tsv` |
| Match the feed to the roads | once per map file, and when the feed's configuration changes | `traffic_server match` (Python) | roads, `metro_config.xml.gz` | `<version>/<Region>.match.json` |
| Publish | every 30 seconds | `traffic_server publish` (Python) | matching, `stat_sample.xml.gz`, `incident.xml.gz` | `<version>/<Region>.traffic`, `<version>/<Region>.incidents` |

The road export has one line per road: feature id, one-way (0/1), class, link (0/1), ref and the
points. The class is `motorway` for `highway=motorway` and `motorway_link`, `trunk` for the other
roads of the trunk class, then `primary` and `secondary`; the matcher treats `motorway` as it treats
`trunk`. (Exports kept as `.roads.tsv` do not tell the two apart. `rematch` keeps its exports as
`.roads2.tsv` and so never reads them.)

Only the first step reads map files, so only it needs the C++ code. The Python part uses the standard
library only and lives in `tools/python/traffic_server`.

```bash
# Once per map file.
build/debug/traffic_tool --mwm maps/261110/US_Minnesota_Minneapolis.mwm --resources_path data \
  --dump_roads work/US_Minnesota_Minneapolis.roads.tsv
cd tools/python
python3 -m traffic_server match --roads work/US_Minnesota_Minneapolis.roads.tsv \
  --out work/match/261110/US_Minnesota_Minneapolis.match.json

# Keeps running. Serve www/ with any web server and give its URL to the app.
python3 -m traffic_server publish --match work/match --out www
```

`match` also writes `<Region>.incident_roads.json.gz` beside the match file: the roads incidents are
placed on (see [Incidents](#incidents)). `publish` handles every `<version>/<Region>.match.json` it
finds, so one process serves several regions and several map versions. Tests:
`python3 -m unittest discover -s traffic_server/tests -t .` in `tools/python`.

## Matching

MnDOT describes its roads as corridors: one direction of one road as a line of nodes, some of which
are detector stations. A road segment of the map belongs to a corridor if

- it is not a ramp, and its class is trunk, primary or secondary,
- its ref has the number of the corridor's route (`I-35W` and `I 35W`); a corridor without a route
  number, a named street, accepts any road,
- its middle is within 80 m of the line through the corridor's nodes, or within 40 m for a corridor
  without a number,
- it runs in the direction of the corridor, within 30°. This tells the two carriageways of a
  freeway apart, and picks the direction of a two-way road.

The segment then takes the speed of the nearest station along the corridor, up to 3 km away.
Nodes more than 5 km apart are not connected.

The line through the nodes is not the road. Half of the nodes are more than 275 m apart and some
2 km, so in a curve the road leaves the line; that is what the 80 m are for (at 150 m roads of other
corridors come in). Where that is not enough, the segments of a feature that lie between two
segments of the same corridor go to that corridor too, placed along it as they lie along the road.
The same holds across features: from the last segment of a corridor on a feature the road is followed
through the features that start where it ends, as long as exactly one of them is a road (not a link)
whose ref suits the corridor, for at most 5 km. If it comes to a segment of the same corridor farther
along it, and the way along the road is as long as the way along the corridor within a quarter (or
200 m), the segments passed go to the corridor. On map 261110 that is 239 segments, 11.6 km, 9.5 km of
them motorway (US 12 west of I-494, where the nodes are far apart), and no segment changes its station.

The number alone is not the road:

- `I-35W CD`, `T.H.77 CD 2` are collector/distributor roads beside the road of that number. Such a
  corridor needs the number in the ref as well, and gets only what the corridor of the main road
  leaves. On the map these roads are ramps or have no ref, so today their stations (10 in
  Minneapolis) have no segments.
- `I-394 Rev` is the reversible express lanes. The map marks them (`I 394 EXPR;US:I:Express/394`);
  such a road goes to a `Rev` corridor or to none, never to the main road, whose speed is another.
  The lanes are one two-way road on the map: the eastbound corridor has its eastbound direction and
  the westbound one the other.
- The network is not compared: MnDOT calls US 10 `T.H.10`, and T.H.62 continues as County Road 62
  (`CR 62;62`) for its last 200 m, where it still has nodes.
- A corridor whose road has another number on the map needs an entry in `Params.aliases`. There is
  one, checked on the map: I-394 west of I-494 is `US 12` only. A road with the corridor's own
  number goes first. Do not add an alias to give a station at the end of a corridor a road: S210
  (I-494 NB) and S587 (T.H.36 EB) sit on the ramps to I-94 and from I-35W.

A station on an entrance or exit node (15 of them) is listed without segments: the node is on the
ramp, and most of these have merge or exit detectors. A station id on two nodes is one station with
the limit of the first; there is none today.

A station that has segments also gets its neighbours, for the publisher to estimate it when it has
no speed (see [A station without a speed](#a-station-without-a-speed)). In the match file:

```json
"S42":{"limit_mph":60.0,"runs":[[1234,0,7,false]],"near":[["S41",585],null]}
```

`near` is the nearest station with segments upstream and the nearest downstream, each with the
metres to it along the line through the corridor's nodes, or `null`. MnDOT lists the nodes of a
corridor in the order of travel, so the station before is the one upstream. Stations without
segments are passed over and the distance goes on through them: those outside the map, and those on
an entrance or exit node, which is not on the line. Nodes more than 5 km apart break the chain as
they break the corridor: `null` on both sides of the break. A station without segments has no
`near`, and neither has a match file written before there was one; such a file is read as before,
and nothing is estimated from it until `rematch` has replaced it (it does, the file differs).
In Minneapolis `near` makes the match file 221 KB instead of 159 KB.

- The metres are along the line through the nodes, not along the road, so they are shorter than
  the road in a curve, and they run across a hole of the matching as if the road were there. The
  2,000 m of the estimate are somewhat generous for both.
- A `near` that is not as above (not two entries, an entry that is not `null` or an id and a
  distance of zero or more) is read as none for that station, with one warning for the file. The
  station's roads are used all the same: neighbours are not needed to publish what is measured.
- `rematch` from a checkout older than `near` writes match files without it, which differ from
  those of the bucket and replace them: the estimates end without a word, but for
  `filled_stations` going to 0. Run `rematch` from a checkout that has it.

`matcher.report()` gives the totals and, by corridor, the number of stations without segments. Keep
it from one map version to the next: a corridor that appears in it or grows has lost its roads.
Besides the above, stations stay without segments where they are outside the map, where several
stations are closer together than a segment of the map is long, and where the node is not on the
road (S1270 and S1271 of U.S.12 are 400 m from it).

## Publishing

- The speed of a station is the median of the samples of the last 90 seconds.
- The speed group is the speed as a share of the speed limit at the station, with the thresholds of
  `libs/traffic/speed_groups.cpp`.
- A station without a speed (no vehicles, or a failed detector) publishes nothing for its segments,
  unless the stations around it give an estimate: see
  [A station without a speed](#a-station-without-a-speed).
- If the feed stops, the last sample is published for five minutes and then the files say "no traffic".
  The feed has stopped when no sample with a newer time stamp has arrived for that long, by the
  monotonic clock of the machine: neither the feed's clock nor the machine's has to be right. A
  sample older than the last one, or more than two minutes ahead of the machine's clock, is ignored
  with a warning.
- A failure of the feed or of one region's file is logged and does not stop the others or the loop.
- The samples are read within 10 s from the start of the request (`sources.SAMPLES_DEADLINE_S`,
  with a socket timeout of 5 s, the same mechanism as the incidents below), at most 1 MiB and 2 MiB
  unpacked: about 70 and 20 times the feed of 2026-11-27 (14,598 bytes, 99,331 unpacked, 1,815
  stations). They are parsed without a tree (`mndot.parse_samples`, expat's events), so a feed at
  the bounds costs about nothing: measured, a feed of 2 MiB of the smallest elements raised the
  peak RSS by 0.1 MiB, where the reader before (8 MiB, a tree) went from 54 to 233 MiB.
- When `publish` ends (SIGTERM, Ctrl-C, or a crash it can still react to), it writes "no traffic"
  for every region, so that the last jam does not stay on the web server.
- With `--once`, one sample is published whatever its age; if it cannot be read, the files are left
  alone and the exit code is 1.
- A file that did not change is not rewritten, so the web server keeps answering `304 Not Modified`.
  Files are replaced in one step.
- A file says when it was made, in steps of five minutes: traffic that stays the same is written
  again once per step. The app does not use traffic older than 15 minutes by the clock of the web
  server (its `Date` header), so the clocks of the publisher and of the web server have to agree, and
  an app that is asking for a region stops using the files of a dead publisher 10 to 15 minutes later.

For Minneapolis (map version 261110) the matching covers 1,745 stations and 22,678 road segments,
and the published file is about 4.7 KB, or 3.5 KB with the estimates below (they join stretches).
The other three map files of Minnesota have few detectors: 128 stations in Saint Cloud (I-94), 31 in
North (Duluth) and 27 in Rochester, with files of 100 to 350 bytes.

### A station without a speed

About 280 of the 1,745 stations of Minneapolis had no speed in each of three samples of a Monday
morning, 277 of them in all three: a `sample` without attributes in the feed. Most are a single
station between two that work,
0.2 to 1 km of road without a colour. The stretch of such a station is estimated
(`runs.estimates`):

- The station gets an estimate if, along its corridor, the nearest station with a speed upstream
  and the nearest downstream are each at most 2,000 m away (`runs.FILL_MAX_M`), with no break of the
  corridor in between: the `near` of the match file, followed from station to station. Both sides
  are needed. One side says nothing about where a jam ends, and no value is better than a guess.
- The estimate is the share of the speed limit, interpolated by distance:
  `f = (f_up × d_down + f_down × d_up) / (d_up + d_down)` with `f_x = speed_x / limit_x`. The
  station's segments get the speed group of `f` times its own limit. Halfway between 30 and 60 mph,
  all three with a limit of 60, that is the group of 45 mph.
- Several stations without a speed in a row are each estimated from the same two stations with one,
  if both are within the 2,000 m of each.
- Per segment the measured value of the feed goes first, then a value of the crowd, then the
  estimate. A closure wins over all three.
- An estimate is published like any value: the file does not mark it, and the app cannot tell.
- At the limit: the app refuses a file of more than 262,144 segments whole, and what counts least
  gives way first, each with a warning. The estimates are left out, then the crowd's values, and
  only if the closures do not fit with the feed alone, the closures.
- Making the estimates cannot cost what is measured: if it fails in any way, the file is written
  without them, with the warning "no estimates" and the type of the error.
- A station that never reports is estimated for as long as the stations around it report. Its
  stretch then has a colour day after day that was never measured there: about 277 of the 1,745
  stations of Minneapolis were silent in all three samples of 2026-11-30. A jam that begins and
  ends within such a stretch is not seen.
- The log line of a cycle of the service has `filled_stations`, the stations estimated in all
  regions (stations, not segments), and its message says "163 estimated" after the stations with a
  speed. `publish` logs "163 stations without a speed estimated".

On the samples of 2026-11-30 08:36 to 08:44 CST, 162 to 167 stations of Minneapolis were estimated,
83 to 88 km of motorway, nearly all of them free flowing. What stays without a colour: a station
with a station that works on one side only or on none, or farther than 2,000 m, and the holes of the
matching itself.

## Running it as a service

`publish` survives the failures of the feed, but not `kill -9`, a reboot or a full disk, and then
the files it wrote last stay on the web server. Run it under a supervisor that restarts it, and
watch the heartbeat:

```ini
[Service]
WorkingDirectory=/srv/traffic/tools/python
ExecStart=/usr/bin/python3 -m traffic_server publish --match /srv/traffic/match --out /srv/traffic/www
Restart=always
RestartSec=5
```

- Every cycle that left all files as they should be touches `<out>/.heartbeat`. The traffic files
  cannot serve as a sign of life, because one that did not change keeps its time. A heartbeat older
  than a few minutes means the publisher is dead or cannot write, and the traffic files should not
  be served: alert on it, or let the monitor remove them.
- A feed that is down does not stop the heartbeat. The files are right then ("no traffic" after
  five minutes), and the log has the warning.
- At start-up `publish` removes the `.tmp-*` files a killed publisher left in `<out>`, so run one
  publisher per directory.

## Without a server: Google Cloud

`python3 -m traffic_server serve` is the same publisher as a small web service that does one cycle
per `POST /`. On Google Cloud it runs as a Cloud Run service that scales to zero, called once a
minute by Cloud Scheduler, and writes to Cloud Storage; the app downloads straight from the bucket:
`https://storage.googleapis.com/<public bucket>/` is the traffic base URL.

| Piece | Setting |
| --- | --- |
| Public bucket | `<version>/<Region>.traffic`; everybody may read objects (`roles/storage.legacyObjectReader`, which cannot list), the service may write |
| Private bucket | `match/<version>/<Region>.match.json`, uploaded by hand per map file, `roads/<version>/<Region>.incident_roads.json.gz` (written by `rematch`), and `state/samples.json`, the service's memory between calls |
| Cloud Run service | image of `deploy/gcp/Dockerfile`; no unauthenticated calls, one instance at most, one request at a time; `TRAFFIC_PUBLIC_BUCKET`, `TRAFFIC_PRIVATE_BUCKET`; its own service account with `roles/storage.objectUser` on both buckets, and no role on the deploy bucket of the report server's code (`deploy/gce/README.md`) |
| Cloud Scheduler job | `* * * * *`, `POST` to the service with an OIDC token of a service account that has `roles/run.invoker` on it |

```bash
gcloud builds submit tools/python/traffic_server \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml --substitutions _IMAGE=<image>
gcloud run deploy traffic-publisher --image <image> --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account <publisher account> \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=<public>,TRAFFIC_PRIVATE_BUCKET=<private> \
  --command python3 --args="-m,traffic_server,serve,--window,150"
```

Differences from the loop:

- One sample a minute. `--window 150` keeps three samples for the median.
- A feed that has stopped is noticed by the clock of the service, and the files then say "no traffic".
- Nothing clears the files if the service itself stops being called: the last traffic stays in the
  bucket. The app stops using it after 15 minutes, by the time in the file. Set up the alert below
  to hear of it.
- The storage provider sees the requests of the app (IP address, region file). No access logs are
  enabled on the bucket.

### New map versions and new stations

A match file is for one build of one map file and for the stations of the feed on the day it was
made. `rematch` keeps the match files of the bucket up to date; run it once a day where the
repository and a built `traffic_tool` are:

```bash
python3 -m traffic_server rematch --private-bucket <private> \
  --token-command "gcloud auth print-access-token" \
  --work <directory it may keep> --traffic-tool build/debug/traffic_tool
```

#### As a GitHub Actions workflow

`.github/workflows/traffic-rematch.yaml` does this once a day (12:30 UTC) on a runner of GitHub, so
no machine of ours has to be on. It builds `traffic_tool` when what the tool is built from has
changed and keeps it in a cache, as it keeps the exported roads of the map version. It has no stored
key: GitHub signs a token that says which repository and workflow the run is, Google Cloud exchanges
it (workload identity federation) for a one hour token of a service account that may read and write
`match/` and `roads/` of the private bucket. It can also list the names of the other objects of the
bucket, not read them: listing is asked of the bucket and cannot be limited to a prefix.

A scheduled workflow runs only from the default branch of the repository, with the file as it is
there. The file checks out `TRAFFIC_BRANCH`, so the default branch needs nothing but the file; a
default branch that is reset to that of the repository it was forked from loses the file and the
schedule. Start it by hand from the default branch only: Google Cloud refuses any other. It does
nothing where the variables `TRAFFIC_WIF_PROVIDER` and `TRAFFIC_BRANCH` are not set.

Set up once (`g` is `gcloud --configuration <your gcloud configuration> --project <project>`):

```bash
g services enable sts.googleapis.com iamcredentials.googleapis.com
g iam service-accounts create traffic-rematch --display-name "Traffic re-matching (GitHub Actions)"
SA=traffic-rematch@<project>.iam.gserviceaccount.com
B=<private bucket>
# Objects under match/ and roads/ only. The first clause is for listing, which is asked of the bucket.
g storage buckets add-iam-policy-binding gs://$B --member serviceAccount:$SA --role roles/storage.objectUser \
  --condition "title=match-and-roads,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/$B/objects/match/') || resource.name.startsWith('projects/_/buckets/$B/objects/roads/')"
# Only this workflow file on the default branch of this repository, by the id of the repository
# (gh api repos/<owner>/<repository> -q .id): a name can be taken by someone else after a rename.
g iam workload-identity-pools create github --location global
g iam workload-identity-pools providers create-oidc traffic-rematch --location global \
  --workload-identity-pool github --issuer-uri https://token.actions.githubusercontent.com \
  --attribute-mapping "google.subject=assertion.sub,attribute.repository_id=assertion.repository_id" \
  --attribute-condition "assertion.repository_id == '<id>' && assertion.workflow_ref == '<owner>/<repository>/.github/workflows/traffic-rematch.yaml@refs/heads/<default branch>'"
g iam service-accounts add-iam-policy-binding $SA --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/<project number>/locations/global/workloadIdentityPools/github/attribute.repository_id/<id>"
```

Then the repository variables `TRAFFIC_WIF_PROVIDER`
(`projects/<project number>/locations/global/workloadIdentityPools/github/providers/traffic-rematch`),
`TRAFFIC_REMATCH_SA`, `TRAFFIC_PRIVATE_BUCKET` and `TRAFFIC_BRANCH`. None is a secret. To switch it
off: delete the variable `TRAFFIC_WIF_PROVIDER`, or the provider.

The workflow must run the code that the publisher runs: one that is older than a field of the match
file writes files without it (see "near" above).

- The map version is that of `data/countries.json`, the one an app built from the repository
  downloads (`--map-version` overrides it). The regions are those of the newest map version in the
  bucket (`--regions` overrides them).
- For a map version it has not seen, it downloads each map file, exports its roads with
  `traffic_tool` and keeps only the roads, in `--work`.
- An export without a `motorway` and a `trunk` road that are not links fails the region, and
  nothing is uploaded for it: the report server's rule on trunk roads depends on the two being told
  apart, and `DumpRoads` has no C++ test. Every region served so far has hundreds of each (the four
  of Minnesota, map version 261110); a region that really lacks one would need an exception in
  `rematch._check_classes`.
- It also writes the index of the roads a phone may report on to `roads/<version>/<Region>.reportable.json`
  if the bucket has none or a different one: `{"version": 1, "roads": [[fid, segments, oneway, motorway], ...]}`
  ordered by feature id, with the roads of class `motorway` or `trunk` that are not links (the rule of
  `traffic::IsReportableRoad`), `segments` the number of segments of the feature and the last two
  0 or 1. `roads_index.RoadIndex.parse` reads it. It is written also if the matching is refused.
  Failing to write it fails the region.
- It also writes the roads incidents are placed on to `roads/<version>/<Region>.incident_roads.json.gz`
  if the bucket has none or a different one, also if the matching is refused (see [Incidents](#incidents)).
  Failing to write it fails the region.
- After the regions it writes `roads/manifest.json`, the list of every index under `roads/`:
  `{"version": 1, "regions": [[<map version>, "<Region>"], ...]}`, sorted, whenever it differs from
  the one in the bucket, also when a region failed (`rematch.update_manifest`). The report server
  knows the regions from it. Failing to write it is exit code 1.
- Every run matches against the configuration of the feed of that day and uploads a match file only
  if it differs from the one in the bucket. The service reads new match files within ten minutes.
- A matching with less than 80 % of the stations of the one before (of the same map version, or of
  the newest earlier one) is not uploaded: that is more likely a broken map file or feed than the truth.
- The exit code is 1 if a region failed or was refused; the other regions are still done.
- Match files of old map versions stay and are still published, for apps with older maps. Remove
  them by hand.

### Alert

Every cycle writes one line of JSON to the log. `deploy/gcp/healthy-cycles-metric.json` counts the
cycles that wrote traffic from a fresh sample (`ok` and not `stale`), and `deploy/gcp/alert-policy.json`
opens an incident when there was none for ten minutes: the scheduler stopped, the service fails or
the feed stopped.

```bash
gcloud logging metrics create traffic_healthy_cycles \
  --config-from-file=tools/python/traffic_server/deploy/gcp/healthy-cycles-metric.json
```

Then create a notification channel and the policy, in the console (Monitoring → Alerting) or with
`POST https://monitoring.googleapis.com/v3/projects/<project>/alertPolicies` and the policy file
with `"notificationChannels": ["<channel name>"]` added. The alert tells that something is wrong;
it does not remove the files.

The report server ([Crowd reports](#crowd-reports)) has its own: `deploy/gcp/crowd-states-metric.json`
(`traffic_crowd_states`) counts the publisher's cycles whose log line has a non-null `crowd_age`,
that is that found a usable `crowd/state.json` (filter `jsonPayload.crowd_age>=-60`: a usable state
may be up to `crowd.MAX_STATE_FUTURE_S`, 60 s, ahead, with a negative age), and `deploy/gcp/crowd-alert-policy.json` opens an
incident when there was none for ten minutes: the report server is down or cannot write the state.
The publisher's own alert does not see this, since a cycle without a crowd state is still `ok`.
Both were created through the REST API on 2026-11-28 (`gcloud alpha` and `beta` were not installed;
`g` as in the GCE README). The metric's filter was widened from `>=0` to `>=-60` the same day, with
a `PUT` of the file to `…/metrics/traffic_crowd_states`:

```bash
curl -X POST -H "Authorization: Bearer $(g auth print-access-token)" -H "Content-Type: application/json" \
  --data-binary @tools/python/traffic_server/deploy/gcp/crowd-states-metric.json \
  https://logging.googleapis.com/v2/projects/greenlight-maps-traffic/metrics
# The policy file with "notificationChannels": ["<the channel "Traffic alerts">"] added:
curl -X POST -H "Authorization: Bearer $(g auth print-access-token)" -H "Content-Type: application/json" \
  --data-binary @policy.json https://monitoring.googleapis.com/v3/projects/greenlight-maps-traffic/alertPolicies
```

## Incidents

Both publishers (`publish` and `serve`) also read MnDOT's active incidents,
`https://data.dot.state.mn.us/iris_xml/incident.xml.gz` (`--incidents`, a file or a URL; `--no-incidents`
for none), every cycle, and write `<version>/<Region>.incidents` beside every `.traffic` file, dated
like it and with the same cache headers. The format is in
`docs/superpowers/specs/2026-11-29-traffic-project-2b-incidents.md` ("The file"); `incidents_format.py`
writes and reads it. Crashes, stalls, roadwork and hazards that are not cleared are published.

- **Placing** (`incidents.place`): the incident goes on the nearest segment of a motorway or trunk road
  of the map file, links included, within 40 m (point to segment, in a metric projection about the
  incident) whose direction of travel is within 80° of the feed's `dir` (`NB` 0°, `EB` 90°, `SB` 180°,
  `WB` 270°). The angle is wide because `dir` is the nominal direction of the route, not a compass
  heading: US 10 "WB" runs at 344° north-west of Anoka. A segment's direction 0 is the order of the
  feature's points; a one-way road has only direction 0, a two-way road gives the direction that
  agrees. The map file stores a road tagged `oneway=-1` with its points reversed, in the direction of
  travel (`generator/osm2type.cpp` sets `SetReversedGeometry`, `FeatureBuilder::SetLinear` reverses
  them), and `traffic_tool --dump_roads` writes the points in the order of the map file, so direction 0
  of a one-way road is its direction of travel.
- **Route**: the roads whose ref has the number of the incident's `road` come first, by the rule of the
  station matching (`matcher.route_number` and `matcher.ref_numbers`, with its aliases: `I-94` and
  `I 94;US 52`, `T.H.100` and `MN 100`, `U.S.10` and `US 10`, `I-394` and `US 12`). If one of them is a
  candidate, only they are; otherwise the plain rule still finds the nearest road, but only to choose
  the region: the incident is published as a point (below).
- **Main line only** (`incidents.on_main_line`): an incident is published on its segment, with its
  lanes, only if all three hold: it was placed on a road of its route, its `lane_code` is `Mainline`,
  and that road is not a link. The road of the incident must be the main line too: MnDOT's corridors
  beside it with its number (`I-94 CD`, `I-394 Rev`, `I-94 Byp`, `matcher.parse_route`) are points,
  since the map may have no road of their own to put them on. Every other incident is a point: no
  segment, no lanes, never closing.
  The app draws an incident's icon at the feed's point and uses the segment only for the navigation
  line and the closure, so a ramp incident, or one of a road beside the motorway (Wayzata Blvd beside
  I-394), is an icon on the map and nothing more; a driver on the main line is not told of lanes that
  are not his. The file has no lane code, so for a `lane_code` other than `Mainline` the detail says
  it, in words where IRIS's code is common (`us.mn.state.dot.tms.LaneCode`, as `incident.xml` writes
  it: `Exit` and `Wrong Way` "Exit ramp", `Merge`, `Queue` and `Passage` "Entrance ramp", `CD Lane`
  "Collector road", `Shoulder`, `Auxiliary` "Auxiliary lane", `HOV` "HOV lane", `HOT` "Express lane",
  `Bypass` "Ramp meter bypass", `Omnibus` "Bus lane", `Reversible` "Reversible lane", `Parking`
  "Parking lane"), cleaned as it is otherwise: "Exit ramp: Debris", or "Exit ramp" without a detail.
- **Ties**: if a second candidate is within 5 m of the nearest distance, the incident is not placed (a
  frontage road with the same number, the ramp where it leaves the main road). A road whose nearest
  point is an end of it lying on the other road (within 1 m) is the next feature of the same road, not
  a tie.
- **Regions**: every incident is in one region of a map version at most. A placed one is in the region
  whose roads place it (if two do, as with a road across a border, the smaller distance, then the region
  name that sorts first). One that no region places is published as a point, without a segment, in the
  region whose nearest motorway or trunk road is nearest to it (the same tie rule), if that is within
  2,000 m; farther from every road it is published nowhere. Of a feed of more than 5,000 incidents the
  5,000 most recently reported are placed, and a region with more than 1,000 keeps the 1,000 most
  recently reported, both with a warning.
- **Closure** (`incidents.closes`): an incident on its segment (the three rules above) whose every
  travel lane (shoulders not counted) is blocked and whose road's direction is within 60° of `dir`
  closes that segment. So US 10 "WB" at 344° is shown on its road but never closes it, nor does an
  incident of one road that lies on another. Nor does one with a second road of its route that is not
  a link and runs the same way within 40 m (a collector or express carriageway beside the main line,
  15 m away, or one that merges into it further on): which of the two is blocked is not certain
  enough, so it is published with its segment and lanes but closes nothing. The pieces of one road
  split into features end to end (a short piece at a bridge) are one road, however many lie within
  40 m: a piece joined to the nearest one through a chain of shared ends, each nearest to the incident
  at its end, is not a second road; a road beside the incident is nearest at a point within it. The
  traffic file gets a one-segment `TempBlock` run there, which wins
  over the feed's and the crowd's value (`runs.with_closures`). Nothing else of an incident
  changes the traffic. A closure is that one segment, between two points of the feature: tens to a
  few hundred metres, whatever the length of the real closure, which the feed does not give. It makes a
  route leave the road at the last exit before the segment, but a route that joins the road after the
  segment is not kept off it, even inside a longer real closure. For the arrival time a closed
  segment counts like standing traffic (G0); the route weight still avoids it
  (`routing::CalcTrafficFactor`).
- **Failures**: the incidents are optional and never change the traffic files otherwise. Whatever fails
  (the feed cannot be read or parsed within 5 s, its time is more than 15 minutes old or more than two
  minutes ahead, the placing, the encoding) gives dated incidents files without incidents and no
  closures, and the cycle goes on (`incident_files.publish`, the one place that catches it). Except
  one missed read: both publishers keep the last feed they read in memory (`Published.feed`, in
  `Publisher` and `cloud.Memory`), and when the feed cannot be read or parsed they use that one, while
  its own time is 300 s old at most by the cycle's clock (`incident_files.HOLD_S`). So one failed read
  neither drops every incident for a minute nor opens a closed road and closes it again, which would
  rebuild every route through it twice. After the 300 s it fails as above; a feed that is read but is
  itself more than 15 minutes old or more than two minutes ahead fails at once, and a new instance
  has nothing to hold. The feed is read with a socket timeout of 2 s and a deadline of 5 s from the
  start of the request, checked
  before every read of the socket, each of which waits at most the time left: once the headers are
  in, a server that is silent or sends a byte at a time costs the cycle about 5 s at most
  (`TimeoutError`; the connection and each read of the headers wait at most 2 s). It may be at
  most 1 MiB, 4 MiB unpacked. Closures that fail leave the region's traffic as without them
  (`runs.closed_runs`). So do closures that would take a traffic file beyond the 262,144 segments
  the app accepts (`traffic_format.MAX_SEGMENTS`, `TrafficInfo::kMaxSegmentsCount`), which it would
  refuse whole: the crowd runs are left out first, then the closures (`TooManySegments`); a
  real Minneapolis file has 22,678 segments. An incidents file that cannot be written is logged and is not a failed
  file: `ok` and the heartbeat are as without incidents. Nothing of the incidents path logs more than
  the type of an exception, without a traceback: the text could carry the feed's. The log line of
  `serve` has `incidents` (the number published, `null` after a failure), `incidents_error` (the
  exception's type, or `MissingIncidentRoads` or the type of what is wrong with a region's roads
  object), `incidents_placed`, `incidents_closing` and `incidents_held_s` (the age of the feed used in
  place of one that could not be read, `null` when it was read; `incidents_error` then still has the
  type of the failure). When `publish` stops, the incidents files are
  emptied with the traffic files.
- **Roads** (`incident_roads.py`): `rematch` writes `roads/<version>/<Region>.incident_roads.json.gz`,
  gzip of `{"version": 1, "roads": [[fid, oneway, link, ref, [lat, lon, ...]], ...]}` with the motorway
  and trunk roads (links included), ordered by feature id, the coordinates in integers of 1e-5 degrees.
  For map version 261110: Minneapolis 474,331 bytes (11,505 roads), North 183,029 (2,692), Rochester
  245,384 (4,398), Saint Cloud 208,040 (3,271). Parsed, the four take 11.0 MiB (Minneapolis 3.9 MiB,
  21 MiB at the peak of parsing it, 1.6 s on a Mac), against the 256 MiB of the Cloud Run service. The
  publisher reads each object again every ten minutes, like the match files, and parses it only when
  its bytes changed; one that is missing or cannot be read or parsed keeps the roads it had, is told
  in `incidents_error`, and is read again after the same ten minutes.
- **Bounds of the roads object**: it is refused before it is parsed if it inflates to more than 8 MiB
  (Minneapolis is 1.76 MB, so 4.8 times that), and before its grid is built if a segment is longer
  than 20 km (the longest of Minnesota is 5.3 km, in Rochester) or a point is more than 1,000 km from
  the median point (the farthest of Minnesota is 333 km, in North). The grid takes the cells of pieces
  of 250 m of every segment, so its size grows with the length of the roads, not with their boxes.

Measured on 2026-11-29 with two cycles of `publish` against the live feeds. With the first rules
(60°, an unplaced incident in every region whose box contains it), 5 of 8 incidents were placed:

- US 10 "WB" fell out because the road runs at 344°, 74° off.
- An I-94 "WB" fell out because no motorway or trunk road is within 40 m (the nearest is 529 m away).
- MN 62 "EB" at MN 100 fell out as a tie: a ramp 0.3 m away and MN 62 1.5 m away, both eastbound.
- The two unplaced points that remained showed up in three regions each.

With the 80° angle and one region per incident, 6 of 8 were placed: US 10 at 75°, so it can never
close. The other two were points, each in one region.

With the route rule as well (14:26 the same day, the feed then had 10 incidents), 9 of 10 were placed,
all on a road of their route (MN 101, US 10, I 494, US 2, US 52, US 14, I 35, I 90, I 94). The I-94
incident 529 m from any motorway or trunk road was a point in Saint Cloud only. No incident was
closing, and none was in two regions.

## Crowd reports

`python3 -m traffic_server reports` takes the speed reports of the phones
([TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md) says what a phone sends, and what the server checks and
keeps). It is a small HTTP server: `POST /report` takes one report, `GET /healthz` answers `200`.
It keeps the reports in memory, and once a minute writes the jams to `crowd/state.json`: segments
where at least three senders first seen there within the last 15 minutes report a jam and, of the
three senders first seen there most recently (whatever they report), the middle group is below
`G4` (the rule is in
[TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md#when-a-stretch-becomes-a-jam)). `publish --crowd-state <file>` (and `serve`, from the private bucket) merges that
file into the traffic files with the crowd flag, where the feed has no value; a state older than five
minutes is ignored.

| Option | |
| --- | --- |
| `--private-bucket B` | reads `roads/manifest.json` and the `roads/<version>/<Region>.reportable.json` it lists from the bucket (written by `rematch`) and writes `crowd/state.json` there |
| `--state-dir D` | the same in a directory, for a run on a desk |
| `--host`, `--port` | where it listens; `127.0.0.1:8081` by default, for a proxy on the same machine |
| `--trust-forwarded` | the sender is the last entry of `X-Forwarded-For` of a request from the loopback address |

### On the Mac, with three simulated phones

What was run on 2026-11-28 (`traffic_tool` and the app from the repository, the Python commands from
`tools/python`; `D` a scratch directory):

```bash
# The roads, the road index and the matching.
build/debug/traffic_tool --mwm data/261110/US_Minnesota_Minneapolis.mwm --resources_path data \
  --dump_roads $D/work/US_Minnesota_Minneapolis.roads2.tsv
mkdir -p $D/state/roads/261110
python3 -c "import sys; from traffic_server import matcher, roads_index
open(sys.argv[2], 'wb').write(roads_index.build(matcher.load_roads(open(sys.argv[1]))))" \
  $D/work/US_Minnesota_Minneapolis.roads2.tsv $D/state/roads/261110/US_Minnesota_Minneapolis.reportable.json
python3 -m traffic_server match --roads $D/work/US_Minnesota_Minneapolis.roads2.tsv \
  --out $D/work/match/261110/US_Minnesota_Minneapolis.match.json
# The manifest of the indexes, as rematch writes it: without it the server knows no region.
python3 -c "import sys; from traffic_server import rematch, storage
print(rematch.update_manifest(storage.DirStore(sys.argv[1])))" $D/state

# Three processes.
python3 -m traffic_server reports --state-dir $D/state --port 8781 --trust-forwarded
python3 -m traffic_server publish --match $D/work/match --out $D/www --crowd-state $D/state/crowd/state.json
python3 -m http.server 8782 --bind 127.0.0.1 --directory $D/www

# Three phones report G1 on segments 0-18 of feature 2192 (MN 7 westbound, no detector).
python3 -m traffic_server.simulate_reports --url http://127.0.0.1:8781/ --region US_Minnesota_Minneapolis \
  --map-version 261110 --feature 2192 --first 0 --last 18 --direction 0 --group 1 --senders 3
```

`simulate_reports` is a test tool. It sends one report, with the time rounded down to five minutes
as the phone does, as `--senders` senders told apart by `X-Forwarded-For: 10.0.0.<i>`
(`--first-sender`, `--sender-base`), and prints the status of each answer. That header counts only
for a server started with `--trust-forwarded` and a request from the same machine, so it does not
work against a server anywhere else.

What happened (the traffic file decoded with `traffic_format.decode`):

| Reports | Traffic file, feature 2192 or 2734 |
| --- | --- |
| `G1` on 2192 from two senders | no crowd run |
| `G1` from a third | `Run(fid=2192, first=0, count=19, group=1, crowd=True)` 20 s later |
| `G5` from the same three | the run gone 35 s later |
| `G2` on 2734 (MN 55, trunk) from three senders | no crowd run: on a trunk road only `G0`, `G1` count (since the final review `G2` there is no evidence at all) |
| `G1` on 2734 from the same three | `Run(fid=2734, first=0, count=4, group=1, crowd=True)` 20 s later |
| report server stopped | the run gone 314 s later (the state then 330 s old); the feed's runs stay |

The manifest step was added after this run, with the final review; the server reads the manifest
at start, and again at the first report 10 minutes or more after the last reading, so write it
before starting the server.

The delay is up to a minute for the state and up to 30 seconds for the publisher; after a stop,
five minutes from the last state plus up to 30 seconds. The desktop app
showed the jam: put `EulaAccepted=true`, `TrafficEnabled=true` and
`TrafficBaseUrl=http://127.0.0.1:8782/` into `settings.ini` of a writable directory with the map
file in `261110/`, then

```bash
MWM_RESOURCES_DIR=$PWD/data/ MWM_WRITABLE_DIR=$D/omw/ build/debug/OrganicMaps.app/Contents/MacOS/OrganicMaps \
  --points "44.9394,-93.3558,16" --dst_path $D/shots --width 1100 --height 800
```

A report body as the Android emulator sent it (Plan 3A, feature 3265 of I-94, segments 0-13, `G1`)
was posted with `curl`, with only `t` changed to a current time: `204`, no jam; with two simulated
senders more the state had `[3265,0,14,0,1]`. So it counted as one sender. The traffic file kept the
feed's `G5` there: station S220 covers that feature, and the feed's value stands.

### Running it as a service

Since 2026-11-28 it runs on a Compute Engine VM of the project `greenlight-maps-traffic`; the files
and every command that was run are in
[`tools/python/traffic_server/deploy/gce/`](../tools/python/traffic_server/deploy/gce/README.md).

| Piece | Setting |
| --- | --- |
| Report URL | `https://greenlight.syntroit.com/` (the app adds `report`), since 2026-11-30; in `private.h` as `TRAFFIC_REPORT_BASE_URL`. The VM takes the name from its metadata key `traffic-host`; the earlier `sslip.io` name no longer answers |
| VM | `traffic-reports`, `e2-micro` in `us-central1-a`, Debian 12 (Python 3.11), 10 GB standard disk, static address `34.28.196.30` (`traffic-reports`), network tag `traffic-reports` |
| Firewall | `traffic-reports-web`: tcp 80 and 443 to that tag |
| In front | Caddy from its Debian repository: certificate from Let's Encrypt for the `sslip.io` name, `POST /report` to `127.0.0.1:8081`, everything else 404, no access log, no admin API, a body of at most 1 KB read whole before it is passed on, header/body timeouts of 5/10 s, at most 32 connections to the server, no `Server` or `Via` header |
| The server | `traffic-reports.service`: `python3 -m traffic_server reports --private-bucket greenlight-maps-traffic-private --trust-forwarded` as the user `traffic`, on `127.0.0.1:8081`, `Restart=always` |
| Service account | `traffic-reports`, no project role. On the private bucket, by IAM conditions: `roles/storage.objectViewer` for objects under `roads/`, `roles/storage.objectUser` for objects under `crowd/`. It cannot list the bucket, nor read `match/` or `state/` (checked: 403). `roles/storage.objectViewer` on the deploy bucket `gs://greenlight-maps-traffic-deploy` (since 2026-11-30) |
| Code | `gs://greenlight-maps-traffic-deploy/traffic_server.tar.gz` (a bucket only the operator writes), fetched by the startup script at every boot and installed only if its SHA-256 is the instance metadata `traffic-code-sha256`. Since 2026-11-30 00:03Z: the tree of 982a7e5c3a, SHA-256 `243c3a70…1d5377`, Caddy v2.11.9 (`deploy/gce/README.md`, *After the security audit*) |
| Publisher | `traffic-publisher` revision `traffic-publisher-00010-2sq`, image `publisher:v9`, since 2026-11-30 15:14Z (roll back to `traffic-publisher-00009-q7l`, `publisher:v8`; the match files can stay, v8 ignores `near`). v9 estimates stations without a speed (`filled_stations` in the cycle's log line: 170 in the first cycles after the match files were re-made at 15:16Z): merges `crowd/state.json` and writes the `.incidents` files (its log line has `crowd_age`, `crowd_runs`, `incidents`, `incidents_error`, `incidents_held_s`, `incidents_placed`, `incidents_closing`) |

Rules for running it:

- `--trust-forwarded` is required behind Caddy: without it every phone is one sender.
- Caddy must be the only proxy in front: the server takes the last entry of `X-Forwarded-For`, which
  Caddy writes. A CDN or another proxy in front would make that entry its own address.
- The server listens on `127.0.0.1` only, not on `::`.
- The VM is IPv4-only on purpose. The server counts an IPv6 /64 as one sender, so IPv6 could be
  switched on; check that rule is still there before adding an AAAA record.
- Slow and many clients: Caddy cuts a client after 5 s for the headers and 10 s for the body,
  takes a body of at most 1 KB and reads it whole before it contacts the server
  (`request_buffers`, Caddy v2.7.0 or newer), and opens at most 32 connections to the server
  (`max_conns_per_host`); more requests wait in Caddy. Caddy has no limit per client address.
  The server itself handles at most 40 requests at a time (`report_server.MAX_WORKERS`, a thread
  each: more than Caddy's 32, since a worker is free only once it closed its socket, and Caddy may
  open its next connection before that) and answers `503` at once to a connection beyond them; a
  request must arrive whole within 5 s (`REQUEST_TIMEOUT_S`) and be at most 96 KiB
  (`MAX_REQUEST_BYTES`: the stdlib's 64 KiB for the request line, `414` beyond, and 32 KiB for
  headers and body, `431` beyond). So the requests take
  at most about 40 × 140 KiB = 5.6 MiB (measured: 32 held connections of 92 KiB each added
  4.4 MiB to the process), however many clients connect. With the evidence's 178 MiB at most (see
  [TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md#caps-on-memory-and-on-forged-senders)) and the
  interpreter's 29 MiB, that stays under the unit's `MemoryMax=256M` with the road indexes.
- The process exits 0 if its serving thread dies; the unit restarts it always.
- A restart of the report server loses all evidence, by design.

What is logged on the VM: the report server's journal (start, stop, failures by exception type, a
line when the road manifest is read for the first time or its condition changes, and once an hour
one line of totals: reports taken, used, answered `429`, for an unknown region or map version,
unused for other reasons, and the evidence entries and senders at that moment; numbers only);
Caddy's own log, only its `tls` loggers (the certificate), in a journal namespace kept in memory
only. Left out are among others `http.log.error` and `http.handlers.reverse_proxy`, where a failed
proxying would have the client's address, the `http` logger, which names the certificate
authority's validators at issuance, and TLS handshake errors. Neither log has a client address or
a request line. Caddy's admin API is off. sshd logs the addresses of those who connect to port 22,
which is open to Google's IAP range only (`gcloud compute ssh --tunnel-through-iap`). Google: no VPC flow logs, no firewall logging, no Data Access audit
logs, no Ops Agent, and the VM's scope does not allow it to write to Cloud Logging.

What was checked on 2026-11-28, from the Mac (one address, so the threshold of three senders was
not exercised live; the run on the Mac above covers the rule):

| Request | Answer |
| --- | --- |
| `POST /report` with `{"r":"US_Minnesota_Minneapolis","v":261110,"f":2192,"a":0,"b":5,"d":0,"g":1,"t":<now rounded down to 300>}` | `204` |
| `POST /report` with `{"r":"x","v":"nope"` | `400` |
| `POST /report` with 2,000 bytes, with `Content-Length` or chunked | `413` (Caddy) |
| `POST /report` with a valid report, chunked | `400`: the server wants a `Content-Length` (the app sends one) |
| `GET /`, `GET /report`, `GET /healthz` | `404` |
| `http://…/report` | `308` to `https://` |
| report server stopped, `POST /report` | `502`, and no log line |

`crowd/state.json` was rewritten within the minute (`made` 31 s old) and stayed
`{"version":1,"made":…,"regions":{}}`: one sender is no jam. The publisher's next cycles logged
`crowd_age=13`, `crowd_runs=0`, `ok=True`, `stale=False`, and the Minneapolis file still decoded to
4,324 runs of the feed.

Cost by the pricing pages of that day: the VM and its disk are in the Free Tier; the address is
$0.005 an hour (about $3.65 a month) and the state's writes about $0.22 a month: about $3.87 a month.
The incidents files (since `publisher:v5`) add up to four Class A writes a minute to the public
bucket (regional, $0.005 per 1,000): an unchanged file is not rewritten, so it is one per region
every 5 minutes (a new date) while the incidents stay the same, about $0.18 a month, and at most
one per region and minute, about $0.88 a month.

## Not there yet

- Incidents of other kinds than the four, planned roadwork, message signs and cameras.
- A stretch whose detectors report no speed stays without traffic unless stations with a speed are
  within 2,000 m on both sides; nothing is estimated from one side.
- A hole of the matching is filled only between two stretches of one corridor without a break: not
  past the end of a corridor, not where its nodes are more than 5 km apart, not where the road forks
  into two roads of its number, and not where no station is within 3 km.
- The matching has been checked by eye on the map, not against a reference.
- MnDOT publishes the data without a licence text; its general disclaimer applies. Ask MnDOT before
  running a public service on it.
