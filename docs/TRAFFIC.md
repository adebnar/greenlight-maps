# Traffic

Traffic is a map layer and an input to car routing. It is off by default.

## What leaves the device

Nothing that the app adds about the user: no position, no route, no account and no device or
install identifier. While the traffic layer is on, the app downloads one small static file for each map
region on the screen and around the current position, the same way it downloads maps, and right
after it a second one with the incidents of that region (crashes, stalled vehicles, roadwork,
hazards) from the same server under the same rules. The incidents add nothing the server did not
already see: the same regions, at the same times.

What a traffic server can still see is what any web server sees: the IP address and the user agent
of the request, which region files were asked for (so, roughly, where the map is being looked at
and which region the device is in), and the `ETag` it issued itself coming back in the next request
for the same file.

A release build asks only the server it was built with (`TRAFFIC_DATA_BASE_URL` in `private.h`): the
debug command that chooses another server, which a link could also enter, is not in it, and a server
saved by a debug or an older build is ignored. This fork is built with
`https://storage.googleapis.com/greenlight-maps-traffic/`; and with `TRAFFIC_REPORT_BASE_URL`
`https://greenlight.syntroit.com/`, where crowd reports go once the user turns sharing on.

While the layer is off, no traffic request is made.

The one exception is sharing anonymous speeds, which is off by default and which the user has to
turn on (on Android, *Share anonymous speeds*; it needs the traffic layer). With it on, during car
navigation, the app sends a report for each stretch of motorway that is clearly slower than the map
shows, or where the map shows a jam (the report confirms or clears it), at least 1 km from where the
trip starts and ends and from its intermediate points:

| Key | Meaning |
| --- | --- |
| `r`, `v` | Region and version of the map file |
| `f`, `a`, `b`, `d` | Feature id, first and last segment index, direction of the road |
| `g` | Observed speed group, 0–5 |
| `t` | Time, rounded down to 5 minutes |

Nothing else: no position, no speed, no route and no identifier. A report server sees the IP
address, the time of arrival (delayed at random by up to a minute), the request headers listed in
[TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md#what-is-sent) and these fields.
[TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md) says exactly when a report is sent, how to switch it off
and how to build without it.

## How it works

1. `TrafficManager` (`libs/map/traffic_manager.cpp`) asks for the traffic of every active region once a minute.
2. `traffic::TrafficInfo` (`libs/traffic/traffic_info.cpp`) downloads and decodes the files of a region.
3. The result colours the roads and the route line (drape) and changes the cost of road segments in
   car routing (`libs/routing/edge_estimator.cpp` through `routing::TrafficStash`). Every traffic
   update calculates the active route again. A route in preview, or not started, is replaced by the
   result. A route that is being followed is kept unless the new one saves 3 minutes or 10 % of the
   time left, whichever is larger, or the followed route is closed and the new one is not
   (`routing::ShouldReplaceRouteOnTraffic`, `libs/routing/routing_session.cpp`). A kept route only
   takes the new traffic: the colours of the line and the arrival time change, the voice says
   nothing and the turn and camera notifications go on.
4. After the traffic of a region, `TrafficManager` asks for its incidents (`libs/traffic/incidents.cpp`)
   and hands them to `Framework`, which shows each as a mark on the map (`libs/map/traffic_incident_mark.cpp`,
   the red warning pin of the route warnings for every kind, no art of its own). A tap opens a place page:
   the kind as the title, the road, direction and cross street as the subtitle, and below them the detail
   of the feed, the lanes ("Right lane blocked", "2 of 3 lanes blocked") and how long ago it was reported.
   Turning the layer off removes the marks.

When the server has no files for a region or sends something unreadable, the region has no traffic:
what was shown before is removed from the map and from routing. When the server cannot be reached,
or answers with more than 2 MiB for a file (the app stops reading there), the last known traffic stays for six minutes and is removed then. A traffic file says when it was
made, and traffic made more than 15 minutes ago is not used either: a server can go on answering
long after whatever made its files has stopped. Nothing is shown to the user in any of these cases
and the request is repeated with the next update. The incidents file follows the same rules.

## Speed groups

The traffic on a road segment is one of eight values (`libs/traffic/speed_groups.hpp`):

| Value | Meaning |
| --- | --- |
| `G0` … `G5` | The speed as a share of the free-flow speed, from standing (`G0`, below 8 %) to free (`G5`, above 83 %) |
| `TempBlock` | The segment is closed |
| `Unknown` | No information; routing uses the free-flow speed |

Each value also says where it comes from: an official feed, or reports of the app users. The traffic
server of this repository sets the crowd flag on the jams that three app users reported where the
feed has no value (see [TRAFFIC_REPORTS.md](TRAFFIC_REPORTS.md#what-the-server-does-with-a-report));
everything else is official.

## Server layout

A traffic server is a static file server. For the base URL `https://example.com/traffic/`:

```
https://example.com/traffic/<map version>/<Region>.traffic
https://example.com/traffic/<map version>/<Region>.incidents
```

`<map version>` and `<Region>` are those of the map file, for example `261110/US_Minnesota_Minneapolis`.
Traffic files are valid for one build of one map file only.

If the server has no traffic for a map version any more, it may answer 404 with the newest map
version it supports as the body, and the app reports that the maps need an update. Any other 404
means "no traffic for this region".

The app sends `If-None-Match` with the `ETag` of the previous response for the same file. It asks
for the `.incidents` file of a region only after the server answered for its `.traffic` file; a 404 for
the incidents means "no incidents", not an old map.

### The file: `<Region>.traffic`

The file lists the road segments that have traffic; all other segments have none. A road segment is
named as the map file names it: the feature id, the index of the segment in the feature and the direction.

Layout, zlib-compressed: a version byte (3), the time the file was made as a varuint (seconds since
1970 UTC), the number of runs as a varuint, then the runs. A run is a
stretch of consecutive segments of one feature in one direction with one value:

| Field | Encoding |
| --- | --- |
| Feature id, minus the feature id of the previous run | varuint |
| Index of the first segment | varuint |
| Number of segments minus one | varuint |
| Flags | one byte: bits 0–2 the speed group, bit 3 the provenance (0 official, 1 crowd), bit 4 the direction (0 forward, 1 reverse), bits 5–7 zero |

A varuint is a number in groups of 7 bits, lowest first, one group per byte; the highest bit of a byte
says that another byte follows. Runs are ordered by feature id. If a segment is in two runs, the later one counts.

The app compares the time of the file with the time of the server, the `Date` header of its answer,
and takes traffic older than 15 minutes for no traffic, also when the server answers "not modified"
for a file it got earlier. Without a `Date` header it goes by its own clock. So a server has to make
the file anew every few minutes even if the traffic stays the same; the same traffic again is not
drawn again and does not rebuild a route. The time 0 means "not dated": such a file never gets old;
`traffic_tool` writes it. A time ahead of the clock is accepted.

The file comes from the network, so the decoder rejects anything that is not a complete file of this
version, and a file with traffic for more than 2^18 segments (every traffic road of Minneapolis in
both directions is 218,589).

The app cannot tell whether a file was made for its build of the map: feature ids of another build
would colour the wrong roads. The server must publish a file only under the map version it was made for.

Earlier versions: 2 was the same without the time; 0 and 1 had one value for every road segment of
the map and needed a second file, `<Region>.traffic.keys`, with the list of all segments, about
400 KB per region. The app reads none of them and no longer requests the second file.

### The file: `<Region>.incidents`

The incidents that are active now, cleared ones are left out. Layout, zlib-compressed: a version byte
(1), the time the file was made (varuint, seconds since 1970 UTC; 0 = not dated), the number of
incidents (varuint, at most 1,000), then per incident:

| Field | Encoding |
| --- | --- |
| Kind | one byte: 0 crash, 1 stall, 2 roadwork, 3 hazard |
| Flags | one byte: bit 0 has a segment, bit 1 direction reverse, bit 2 closes the road, bits 3–7 zero |
| Latitude, longitude | two varuints: (degrees + 90) × 10^5 and (degrees + 180) × 10^5, rounded |
| Feature id, segment index | two varuints; present only with bit 0 |
| Reported | varuint, seconds since 1970 UTC |
| Lanes | length byte (0–16) and that many bytes: per travel lane from the left in the direction of travel, 0 open, 1 partly blocked, 2 blocked |
| Detail, road, heading, cross street | four strings: length byte (0–64) and UTF-8 bytes |

An incident without a segment is only a point: it is shown on the map and not used in routing. The
server gives a segment only to an incident on the main line of its own road; one on a ramp or on a
road beside it is a point, with the ramp named in its detail ("Exit ramp: Debris"). The
time of the file is checked as that of the traffic file (older than 15 minutes is no incidents), and
an unreachable server keeps the last incidents for six minutes. The decoder rejects anything that is
not a complete file of this version within these limits; the texts come from the feed and are shown
as they are, without control or direction characters.

### Measured sizes

`US_Minnesota_Minneapolis`, map version 261110, 4,058,460 road segments:

| File | Size |
| --- | --- |
| No traffic | 10 bytes |
| Two jams, 1,110 segments | 410 bytes |
| All 80,233 motorway and trunk segments slowed down | 11,158 bytes |

These are sizes of version 2. The time adds one byte to a file that is not dated and five to one that is.

One region on the screen for an hour is 60 requests of this size at most; with an `ETag` a file that
is still the same is not sent again. A server that dates its files in steps of five minutes sends
traffic that does not change 12 times an hour.

## Traffic server

[TRAFFIC_SERVER.md](TRAFFIC_SERVER.md) describes the tools that make these files from an open traffic feed.

## Trying it without a traffic server

`traffic_tool` writes the traffic file for a map file:

```bash
cmake --build --preset debug --target traffic_tool
build/debug/traffic_tool \
  --mwm /path/to/261110/US_Minnesota_Minneapolis.mwm \
  --out /tmp/traffic \
  --resources_path data \
  --jams "44.9788,-93.2450,400,G1;44.9690,-93.2880,150,TempBlock"
python3 -m http.server 8000 --directory /tmp/traffic
```

- `--jams` is a semicolon-separated list of `<lat>,<lon>,<radius_m>,<group>[,crowd]`. Every road segment
  with an end inside the circle gets the group; later entries win.
- `--major_roads <group>` sets a group for all motorways and trunk roads.
- `--map_version` overrides the version in the output path.
- `--dump_roads <file>` writes the major roads of the map file instead, for the traffic server.

Then point the app at the server with the [debug commands](DEBUG_COMMANDS.md#traffic), entered in the search field:

```
?traffic-server:http://10.0.2.2:8000/
?traffic-layer
```

These are commands of debug builds only. Over `http://` the server must be `127.0.0.1`, `localhost` or, from
the Android emulator, `10.0.2.2`; a phone reaches a server on another computer over `https://` or through
`adb reverse tcp:8000 tcp:8000` and `http://127.0.0.1:8000/`.

On desktop the layer is also in the layers menu; on Android it is in the map layers sheet.

An incidents file next to it comes from the reference encoder of the server, for example a crash with
the right lane of three blocked, reported ten minutes ago:

```bash
cd tools/python && PYTHONDONTWRITEBYTECODE=1 python3 -c "
import time
from traffic_server import incidents_format as f
e = [f.Entry(0, 44.9706, -93.279, None, False, int(time.time()) - 600, (0, 0, 2), '', 'I-94', 'WB', 'Hennepin Ave')]
open('/tmp/traffic/261110/US_Minnesota_Minneapolis.incidents', 'wb').write(f.encode(e, int(time.time())))"
```

The file is dated, so it counts for 15 minutes; `traffic_tool` writes undated traffic files, which do
not get old.
