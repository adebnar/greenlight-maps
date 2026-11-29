# Traffic, Project 2b (incidents) — addendum to the design

The design is `2026-11-27-traffic-design.md`. This adds what MnDOT publishes about crashes, stalls,
roadwork and hazards to the map and to navigation. Asked for by Andrew on 2026-11-29 ("build project
2b"; no cameras). The choices below are mine unless marked.

## What it does

- While the traffic layer is on, the map shows an icon at every active incident of the regions on
  screen. A tap opens the place page: what it is, the road and direction, the cross street, which
  lanes are blocked, when it was reported.
- During car navigation, when an incident lies on the route within 5 km ahead, a line above the
  map says what and how far ("Crash in 2.1 km, right lane blocked"). No voice in this project.
- An incident that blocks every lane of a road closes that stretch for routing and draws it as
  closed, by the value the traffic file already has (`TempBlock`).

## Not in it

Cameras (Andrew). Message signs, road weather. Voice announcements, Android Auto, iOS. Planned
roadwork (the feed has only what is active now). New icon art: existing symbols stand in.

## Privacy

Nothing new leaves the device. The app makes one more request per region and cycle, to the same
server and under the same rules as the traffic file (`<map version>/<Region>.incidents`, only while
the layer is on). The server sees what it already sees. `docs/TRAFFIC.md` says so.

## The source

`https://data.dot.state.mn.us/iris_xml/incident.xml.gz`, about every 30 s. One `incident` element
per active incident: `name`, `event_type` (`INCIDENT_CRASH`, `_STALL`, `_ROADWORK`, `_HAZARD`),
`event_date`, `detail` (optional, e.g. "Debris"), `lane_code` ("Mainline", ramps, …), `road`, `dir`
(`NB`/`SB`/`EB`/`WB`), `location` (optional cross street), `lon`, `lat`, `impact` (one character per
lane, the first and last being the shoulders; the meaning of the characters is to be taken from the
IRIS documentation or source and cited), `cleared`, `confirmed`. Cleared incidents are not published.

## On the server

- The publisher reads the feed in the same cycle as the speeds and writes one `.incidents` file per
  region next to its `.traffic` file, dated the same way. A feed that cannot be read gives files
  without incidents, not old ones, and never hurts the traffic files.
- Each incident is placed on a road of the map file: the nearest segment of a motorway or trunk road
  (links included) within 40 m whose heading agrees with `dir`; the daily re-matching uploads the
  geometry this needs. An incident that fits no road is still published as a point, without a
  segment: it shows on the map and is not used in navigation.
- Closure: an incident on the main line whose every travel lane (not counting shoulders) is blocked,
  and that was placed on a road, puts `TempBlock` on its segment in the traffic file. It wins over
  the feed's and the crowd's value. Nothing else changes speeds.
- Text from the feed is untrusted: lengths are capped, control characters removed.

## The file: `<Region>.incidents`

zlib-compressed: a version byte (1), the time it was made (varuint, seconds since 1970 UTC; 0 = not
dated), the number of incidents (varuint, at most 1,000), then per incident:

| Field | Encoding |
| --- | --- |
| Kind | one byte: 0 crash, 1 stall, 2 roadwork, 3 hazard |
| Flags | one byte: bit 0 has a segment, bit 1 direction reverse, bit 2 closes the road, bits 3–7 zero |
| Latitude, longitude | two varuints: (degrees + 90) × 10^5 and (degrees + 180) × 10^5, rounded |
| Feature id, segment index | two varuints; present only with bit 0 |
| Reported | varuint, seconds since 1970 UTC |
| Lanes | length byte (0–16) and that many bytes: per travel lane from the left, 0 open, 1 partly blocked, 2 blocked |
| Detail, road, heading, cross street | four strings: length byte (0–64) and UTF-8 bytes |

The decoder rejects anything that is not a complete file of this version. The app treats the file
by the rules of the traffic file: older than 15 minutes by the server's clock is no incidents; a 404
is no incidents; unreachable keeps the last ones for six minutes.

## In the app

- `libs/traffic/incidents.{hpp,cpp}`: the incident, the decoder, the fetch.
- `TrafficManager` fetches it after a region's traffic file, keeps the incidents per region and
  hands them on; layer off removes everything.
- A new user mark type for the icons (not saved, not a bookmark); the place page gets its texts
  through the existing title and subtitle fields, so Android and desktop need no new screens.
- Navigation: the route's segments are looked up among the incidents that have a segment; the
  nearest one ahead within 5 km goes into the following info as kind, distance and lanes; Android
  shows it as one line. Strings are new and English only for now.

## Done when

On desktop with the live server, incidents of the Twin Cities show as icons and a tap names them;
on the Android emulator, a simulated drive over a published test incident shows the line and loses
it after passing; a test incident with all lanes blocked makes the route go around.
