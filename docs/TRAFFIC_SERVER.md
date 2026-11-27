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
| Publish | every 30 seconds | `traffic_server publish` (Python) | matching, `stat_sample.xml.gz` | `<version>/<Region>.traffic` |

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

`publish` handles every `<version>/<Region>.match.json` it finds, so one process serves several
regions and several map versions. Tests: `python3 -m unittest discover -s traffic_server/tests -t .`
in `tools/python`.

## Matching

MnDOT describes its roads as corridors: one direction of one road as a line of nodes, some of which
are detector stations. A road segment of the map belongs to a corridor if

- it is not a ramp, and its class is trunk, primary or secondary,
- its ref has the number of the corridor's route (`I-35W` and `I 35W`); a corridor without a route
  number, a named street, accepts any road,
- its middle is within 40 m of the line through the corridor's nodes,
- it runs in the direction of the corridor, within 30°. This tells the two carriageways of a
  freeway apart, and picks the direction of a two-way road.

The segment then takes the speed of the nearest station along the corridor, up to 3 km away.
Nodes more than 5 km apart are not connected.

## Publishing

- The speed of a station is the median of the samples of the last 90 seconds.
- The speed group is the speed as a share of the speed limit at the station, with the thresholds of
  `libs/traffic/speed_groups.cpp`.
- A station without a speed (no vehicles, or a failed detector) publishes nothing for its segments.
- If the feed stops, the last sample is published for five minutes and then the files say "no traffic".
- A file that did not change is not rewritten, so the web server keeps answering `304 Not Modified`.
  Files are replaced in one step.

For Minneapolis (map version 261110) the matching covers 1,735 stations and 21,624 road segments,
and the published file is about 4.7 KB.

## Not there yet

- Closures and incidents (`incident.xml.gz` has crashes and lane blockages as points).
- Stretches whose detectors report no speed stay without traffic; neighbours are not used to fill them.
- The matching has been checked by eye on the map, not against a reference.
- MnDOT publishes the data without a licence text; its general disclaimer applies. Ask MnDOT before
  running a public service on it.
