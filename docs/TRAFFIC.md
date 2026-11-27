# Traffic

Traffic is a map layer and an input to car routing. It is off by default.

## What leaves the device

Nothing that the app adds about the user: no position, no route, no account and no device or
install identifier. While the traffic layer is on, the app downloads small static files for the map
regions on the screen and around the current position, the same way it downloads maps.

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
https://example.com/traffic/<map version>/<Region>.traffic.keys
https://example.com/traffic/<map version>/<Region>.traffic
```

`<map version>` and `<Region>` are those of the map file, for example `261110/US_Minnesota_Minneapolis`.
Traffic files are valid for one build of one map file only.

If the server has no traffic for a map version any more, it may answer 404 with the newest map
version it supports as the body, and the app reports that the maps need an update. Any other 404
means "no traffic for this region".

The app sends `If-None-Match` with the `ETag` of the previous `.traffic` response.

### Keys: `<Region>.traffic.keys`

The list of the road segments of the map file: feature id, segment index in the feature, direction.
It never changes for a map file, so it is downloaded once per app run and kept in memory for the
four most recently used regions. A map file may carry the keys in its `traffic` section instead.

Layout: a version byte (0), the number of features as a varuint, then bit-packed: the gamma-coded
differences of the feature ids, the gamma-coded numbers of segments, one one-way bit per feature.

### Values: `<Region>.traffic`

One value per key, in the order of the keys.

Layout, zlib-compressed: a version byte (1), the number of values as a varuint, then 4 bits per value:
the speed group in the lower 3 bits and the provenance in the upper bit (0 official, 1 crowd).

Both files come from the network, so the decoders reject anything that is not a complete file of
the expected version, and the number of values must match the number of keys.

### Measured sizes

`US_Minnesota_Minneapolis`, map version 261110, 4,058,460 keys:

| File | Size |
| --- | --- |
| `.traffic.keys` | 397,532 bytes |
| `.traffic`, no traffic | 1,996 bytes |
| `.traffic`, 20 jams of 300 m | 3,422 bytes |
| `.traffic`, all 80,233 motorway and trunk segments slowed down | 4,999 bytes |

One region on the screen for an hour is about 0.2 MB of values plus the keys once. The keys are the
expensive part, in download and in memory (about 8 bytes per segment while the region is in use).
A values format that lists the affected segments themselves would need no keys.

## Trying it without a traffic server

`traffic_tool` writes the two files for a map file:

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

Then point the app at the server with the [debug commands](DEBUG_COMMANDS.md#traffic), entered in the search field:

```
?traffic-server:http://192.168.1.10:8000/
?traffic-layer
```

On desktop the layer is also in the layers menu; on Android it is in the map layers sheet.
