# Traffic

Traffic is a map layer and an input to car routing. It is off by default.

## What leaves the device

Nothing that the app adds about the user: no position, no route, no account and no device or
install identifier. While the traffic layer is on, the app downloads one small static file for each map
region on the screen and around the current position, the same way it downloads maps.

What a traffic server can still see is what any web server sees: the IP address and the user agent
of the request, which region files were asked for (so, roughly, where the map is being looked at
and which region the device is in), and the `ETag` it issued itself coming back in the next request
for the same file.

While the layer is off, no traffic request is made.

## How it works

1. `TrafficManager` (`libs/map/traffic_manager.cpp`) asks for the traffic of every active region once a minute.
2. `traffic::TrafficInfo` (`libs/traffic/traffic_info.cpp`) downloads and decodes the files of a region.
3. The result colours the roads and the route line (drape) and changes the cost of road segments in
   car routing (`libs/routing/edge_estimator.cpp` through `routing::TrafficStash`). A change of the
   traffic on an active route rebuilds the route.

When the server has no files for a region or sends something unreadable, the region has no traffic:
what was shown before is removed from the map and from routing. When the server cannot be reached,
the last known traffic stays for six minutes and is removed then. Nothing is shown to the user in
either case and the request is repeated with the next update.

## Speed groups

The traffic on a road segment is one of eight values (`libs/traffic/speed_groups.hpp`):

| Value | Meaning |
| --- | --- |
| `G0` … `G5` | The speed as a share of the free-flow speed, from standing (`G0`, below 8 %) to free (`G5`, above 83 %) |
| `TempBlock` | The segment is closed |
| `Unknown` | No information; routing uses the free-flow speed |

Each value also says where it comes from: an official feed, or reports of the app users.

## Server layout

A traffic server is a static file server. For the base URL `https://example.com/traffic/`:

```
https://example.com/traffic/<map version>/<Region>.traffic
```

`<map version>` and `<Region>` are those of the map file, for example `261110/US_Minnesota_Minneapolis`.
Traffic files are valid for one build of one map file only.

If the server has no traffic for a map version any more, it may answer 404 with the newest map
version it supports as the body, and the app reports that the maps need an update. Any other 404
means "no traffic for this region".

The app sends `If-None-Match` with the `ETag` of the previous `.traffic` response.

### The file: `<Region>.traffic`

The file lists the road segments that have traffic; all other segments have none. A road segment is
named as the map file names it: the feature id, the index of the segment in the feature and the direction.

Layout, zlib-compressed: a version byte (2), the number of runs as a varuint, then the runs. A run is a
stretch of consecutive segments of one feature in one direction with one value:

| Field | Encoding |
| --- | --- |
| Feature id, minus the feature id of the previous run | varuint |
| Index of the first segment | varuint |
| Number of segments minus one | varuint |
| Flags | one byte: bits 0–2 the speed group, bit 3 the provenance (0 official, 1 crowd), bit 4 the direction (0 forward, 1 reverse), bits 5–7 zero |

A varuint is a number in groups of 7 bits, lowest first, one group per byte; the highest bit of a byte
says that another byte follows. Runs are ordered by feature id. If a segment is in two runs, the later one counts.

The file comes from the network, so the decoder rejects anything that is not a complete file of this
version, and a file with traffic for more than 2^20 segments.

The app cannot tell whether a file was made for its build of the map: feature ids of another build
would colour the wrong roads. The server must publish a file only under the map version it was made for.

Earlier versions (0 and 1) had one value for every road segment of the map and needed a second file,
`<Region>.traffic.keys`, with the list of all segments: about 400 KB per region. The app no longer
requests it.

### Measured sizes

`US_Minnesota_Minneapolis`, map version 261110, 4,058,460 road segments:

| File | Size |
| --- | --- |
| No traffic | 10 bytes |
| Two jams, 1,110 segments | 410 bytes |
| All 80,233 motorway and trunk segments slowed down | 11,158 bytes |

One region on the screen for an hour is 60 requests of this size at most; with an `ETag` an unchanged
file is not sent again.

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
?traffic-server:http://192.168.1.10:8000/
?traffic-layer
```

On desktop the layer is also in the layers menu; on Android it is in the map layers sheet.
