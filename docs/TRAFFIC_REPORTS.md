# Traffic reports

With the user's consent, during car navigation the app tells a report server where a motorway is
clearly slower than the map shows, and how fast traffic moves where the map shows a jam, which
confirms or clears it. The server is not built yet (it is Project 3B); until it exists
the report URL is empty and nothing is observed or sent. This page says what the app sends, when,
and what it never sends, so that it can be checked against the code:

- `libs/traffic/crowd_report.{hpp,cpp}`: the report, its JSON and when a report is due.
- `libs/traffic/stretch_tracker.{hpp,cpp}`: which positions count and how they become a report.
- `libs/traffic/crowd_report_sender.{hpp,cpp}`: how a report is sent.
- `libs/map/crowd_reporter.{hpp,cpp}` and the `TRAFFIC_CROWD_REPORTS` blocks of
  `libs/map/routing_manager.cpp` and `libs/map/framework.cpp`: when navigation feeds positions in.

## What is sent

One HTTP request per report:

```
POST <report base URL>/report
Content-Type: application/json
User-Agent: traffic-report/1

{"r":"US_Minnesota_Minneapolis","v":261110,"f":5641,"a":0,"b":4,"d":0,"g":1,"t":1795901700}
```

| Key | Meaning |
| --- | --- |
| `r` | Region: the name of the map file the road is in |
| `v` | Version of that map file |
| `f` | Feature id of the road in that map file |
| `a`, `b` | First and last index of the road segments the car was seen on, `a` ≤ `b` |
| `d` | Direction on the road: 0 forward, 1 reverse |
| `g` | Observed speed group, 0–5 (`G0`–`G5`, see [TRAFFIC.md](TRAFFIC.md#speed-groups)) |
| `t` | Time of the last position on the stretch, seconds since 1970 UTC, rounded down to a multiple of 300 (5 minutes) |

There is nothing else in the body. The app sets no cookie and no other header. On Android the HTTP
client (OkHttp) adds only what any client sends (`Host`, `Content-Length`, `Connection`,
`Accept-Encoding`); a request as it arrived at a test server is under
[Trying it with a local server](#trying-it-with-a-local-server). The Qt (desktop) and Apple clients
add their own headers, such as `Accept-Language`; they were not checked on the wire. Reports sent
over one kept-alive connection can be linked by that connection, beyond the IP address.

## When a report is sent

All of these must hold, or nothing is observed and nothing is sent:

- The build has `TRAFFIC_CROWD_REPORTS` (see [Building without it](#building-without-it)).
- The user turned sharing on, and the traffic layer is on. Turning traffic off turns sharing off.
- A report URL is set: the debug command `?traffic-report-server:` (debug builds only) or
  `TRAFFIC_REPORT_BASE_URL` in `private.h`. Both are empty by default. The URL must begin with
  `https://`; a debug build also accepts `http://`, for a test server. Any other URL counts as none
  (`traffic::GetReportBaseUrl`).
- Car navigation is following a route and the car is on it. Not while following a track, not on
  foot, by bicycle or by transit.

A **stretch** is a run of consecutive positions on one road: the same feature, in the same
direction, in the same map file. A position counts only if

- the road is a motorway or a trunk road, not a link (ramp);
- the road segment has a speed limit in the map, or a later segment of the same road on the route
  has one. The limit stands for the free-flow speed: without one there is nothing to compare with;
- the reported horizontal accuracy is 50 m or better;
- it is at least 1,000 m along the roads from where the trip started (where the first position was
  observed; a rebuilt route keeps counting from the same origin) and at least 1,000 m from the
  finish of the route. An intermediate point of the route is a trip end too: nothing counts within
  1,000 m before the next one, nor within 1,000 m driven after the last one passed.

A position on the same road that does not count ends the stretch without a report. So does a gap of
more than 10 seconds between two positions, a step between two positions faster than 70 m/s (a jump of the
route position), leaving the route, and the end of navigation. A position
on another road completes the stretch even when it does not count itself: leaving a motorway by a
ramp reports the stretch before the ramp, as below. A route rebuilt
because the traffic changed pauses the stretch: it goes on if the next position is on the same road
within 10 seconds, and the moment of the rebuild counts neither distance nor time.

When the car moves on to another road, the stretch is complete. It is reported if

1. it is at least 500 m long, measured along the route from its first to its last position;
2. its average speed (that length over the time between the two positions, without the moments of
   route rebuilds) as a share of the
   lowest speed limit on it gives a speed group (`G0` up to 8 %, … `G5` above 83 %; see
   `libs/traffic/speed_groups.cpp`);
3. and that group says something the map does not:
   - where the map shows a slowdown (`G0`–`G3`) on the stretch, any group is reported: it confirms
     or clears it;
   - where the map shows `G4`, `G5` or nothing, the observed group must be at least two groups
     slower (`G0`–`G3` where nothing or `G5` is shown, `G0`–`G2` under `G4`);
   - where the map shows a closure (`TempBlock`), nothing is reported.

A stretch that reaches 2,000 m is cut there and judged as above; the next stretch starts on the
next road segment. So a long feature gives a report at most every 2 km.

So a drive at normal speed sends nothing, except where the map shows a slowdown that is not there:
then the drive reports what it saw (`G4` or `G5`), which clears it.

## How it is sent

- Each report waits a random time of 0 to 60 seconds before it is sent, so a report does not leave
  at the moment the car passed the road. It does not hide the order: a 500 m stretch in a jam takes
  longer than the 60 seconds, so the reports of a jam arrive in the order the car drove; only the
  moment of each is blurred. Fast reports (a slowdown cleared) can arrive out of order.
- No more than 32 reports wait at a time; more are dropped.
- The request has a 10-second timeout. On Android it applies to each phase (connecting, sending,
  reading the answer), so a request can last up to about 30 seconds. The answer is ignored and the
  app never sends a report again. On Android OkHttp does not resend the request after a failed
  connection either (`retryOnConnectionFailure` is off for it); it still does when the server asks
  for it, with a 503 and `Retry-After: 0` or with a 421 on a shared HTTP/2 connection. Nothing about
  the request is logged: not its URL, its size nor its answer (`HttpClient::SetNoRetryNoLog`). The
  Qt client (desktop) ignores that option: it
  resends once a request an HTTP/2 server refused before any byte came back, and logs the URL at
  debug level when the network fails.
- A server must still accept that a report arrives twice (the Qt client may resend one, and nothing
  on the way promises exactly once) and must not rely on the order of arrival either way.
- Reports still waiting are dropped when navigation ends (arrival, stop, a new route) and when
  sharing or traffic is turned off.

## What is never sent

No position, coordinates or GPS track, no speed in km/h, no route, origin or destination, no
account, device or install identifier, no cookie, no app version. Nothing from the first and the last
kilometre of a trip, nor from the kilometre before and after an intermediate point. Each report
stands alone: nothing in it links it to the other reports of the same drive.

## What a report server can still see

What any web server sees: the IP address the request comes from, the time it arrives (up to a
minute after the car was there) and the headers above. And the report itself: that one road, in
one direction, was slow at about that time. Reports from one IP address within a short time are
likely from one car; the random delay and the 5-minute time make it harder, not impossible, to put
them back into the order of a drive.

The design keeps nothing of this on the server beyond memory: no access log, no request log, and
only the stretches that several senders reported leave it (see
`docs/superpowers/specs/2026-11-28-traffic-project-3-addendum.md`). That is a promise about the
server, which is not built yet; the phone cannot enforce it.

## Switching it on and off

- **Android:** the switch *Share anonymous speeds* in the map layers sheet and in Settings → Privacy.
  It is off by default and can be turned on only while traffic is on. The first time, it explains what
  is shared and turns on only after *Share*. During car navigation an icon below the speed shows
  that sharing is on; tapping it turns sharing off.
- **iOS and desktop:** there is no switch. The setting is kept by the core (`TrafficShareSpeeds` in
  `settings.ini`), so on desktop the debug commands below turn it on in a debug build; this was not tried.
- **Debug commands** (in the search field, [DEBUG_COMMANDS.md](DEBUG_COMMANDS.md#traffic)):
  `?traffic-sharing`, `?no-traffic-sharing`, `?traffic-report-server:<URL>`,
  `?no-traffic-report-server`. A search query can also come from a link (`om://search?query=…`), so
  the two that turn sharing on and choose the server are commands in debug builds only; in a release
  build they are an ordinary search. The two that turn sharing off and remove the server work in
  every build.

## Building without it

The CMake option `TRAFFIC_CROWD_REPORTS` (`cmake/OmimOptions.cmake`, ON by default) and, for
Android, the Gradle property `app.organicmaps.trafficCrowdReports` (`android/gradle.properties`, ON)
switch it off:

```bash
cmake --preset debug -DTRAFFIC_CROWD_REPORTS=OFF
cd android && ./gradlew assembleFdroidDebug -Papp.organicmaps.trafficCrowdReports=OFF
```

Without it no report code is built: not `libs/map/crowd_reporter.cpp`, not the report, the tracker
or the sender in `libs/traffic` (`crowd_report`, `stretch_tracker`, `crowd_report_sender` and their
tests), and the `TRAFFIC_CROWD_REPORTS` blocks are left out. Sharing always reads as off and its
setting is never written, the four debug commands do not exist and the Android switch is hidden.
`nm` of such a desktop binary shows no symbol with `CrowdReport`, `StretchTracker` or
`ReportBaseUrl`. What stays is `traffic::IsTrafficRoad` (`libs/traffic/traffic_roads.cpp`), the
roads traffic is matched for, which `traffic_tool` needs.

## Limits of this version

- Only motorways and trunk roads (not links) are reported: on roads with traffic lights a red light
  looks like a jam.
- Only where the map has a speed limit.
- Only on Android is there a switch.
- No indicator on Android Auto yet: reports are made during car-screen navigation as on the phone,
  but only the phone's navigation screen shows that sharing is on.
- A car standing on the hard shoulder or parked within matching distance of the route looks like a
  jam: it can give one `G0` report. The server design keeps a stretch only when several senders
  report it, which bounds this.
- No report server exists yet (Project 3B), so `TRAFFIC_REPORT_BASE_URL` is empty.

## Trying it with a local server

A few lines of Python that print every request and answer `204`:

```python
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        print(self.command, self.path, dict(self.headers), body.decode(), flush=True)
        self.send_response(204)
        self.end_headers()

ThreadingHTTPServer(("0.0.0.0", 8790), Sink).serve_forever()
```

In a debug build of the app (the Android emulator reaches the computer at `10.0.2.2`; the Android app allows plain HTTP):

```
?traffic-layer
?traffic-report-server:http://10.0.2.2:8790/
?traffic-sharing
```

Then navigate by car along a motorway and feed positions at less than half the speed limit for
more than 500 m of one road, for example with `adb emu geo fix <lon> <lat>` once a second. Reports
arrive up to a minute after each stretch. `traffic_tool --dump_roads` (see
[TRAFFIC.md](TRAFFIC.md#trying-it-without-a-traffic-server)) gives the feature ids and segments of
the roads, to check what arrives.

A report as it arrived from the Android emulator (2026-11-28), with all its headers:

```
POST /report HTTP/1.1
User-Agent: traffic-report/1
Content-Type: application/json
Content-Length: 92
Host: 10.0.2.2:8790
Connection: Keep-Alive
Accept-Encoding: gzip

{"r":"US_Minnesota_Minneapolis","v":261110,"f":3265,"a":0,"b":13,"d":0,"g":1,"t":1795901400}
```
