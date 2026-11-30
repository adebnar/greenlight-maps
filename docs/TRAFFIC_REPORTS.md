# Traffic reports

With the user's consent, during car navigation the app tells a report server where a motorway is
clearly slower than the map shows, and how fast traffic moves where the map shows a jam, which
confirms or clears it. The server is built (`tools/python/traffic_server`, see
[What the server does with a report](#what-the-server-does-with-a-report)) and runs as a development
server ([Where it runs](#where-it-runs)), but no build points at it: the report URL is empty unless
it is set by hand, and until then nothing is observed or sent. This page says what the
app sends, when, what it never sends and what the server does with it, so that it can be checked
against the code:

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
- A report URL is set: `TRAFFIC_REPORT_BASE_URL` in `private.h`, empty by default, which a release
  build accepts only as `https://` (it does not compile otherwise) and uses alone; or, in a debug
  build only, the debug command `?traffic-report-server:`, with the rules of the traffic server:
  `https://`, or `http://` to `127.0.0.1`, `localhost` or `10.0.2.2` (`traffic::GetReportBaseUrl`,
  `traffic::ChooseServerUrl`).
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

The report server of this repository keeps nothing of this beyond memory: no access log, no request
log, and only the stretches that several senders reported leave it, with what that shows (see
[What is written](#what-is-written)). The next section says how, by
function. It is a promise about the server: the phone cannot enforce it.

## What the server does with a report

The report server is `python3 -m traffic_server reports` (`tools/python/traffic_server`,
`report_server.py` and `crowd.py`); how to run it is in
[TRAFFIC_SERVER.md](TRAFFIC_SERVER.md#crowd-reports).

### What is checked

`POST /report` is answered with a status and nothing else: `204` for every report that parsed and
was within the rate limit, whether it was used or not; `400` for what did not parse; `429` over the
rate limit; `500` if the server failed itself. Other paths get `404` and other methods `405`.
Through Caddy, which is in front of the development server, a client can also get `413` (a body
over 1 KB) and `502` (the report server is not running). So the answer does not say whether a
report counted. A report is used only if all of these hold:

- The body is one JSON object of at most 512 bytes, sent with one plain `Content-Length` (no chunked
  body), with exactly the keys `r v f a b d g t` and each once; `r` is 1 to 64 letters, digits,
  spaces, `_` or `-`; the others are whole numbers (not `true`, not `1.0`): `v` of six digits, `f`
  below 2^32, `0 ≤ a ≤ b < 32768`, `d` 0 or 1, `g` 0 to 5 (`crowd.parse_report`). Otherwise `400`.
- The sender sent at most 60 reports in the 5 minutes since its first one of that window; the 61st
  and later get `429` (`Aggregator.add`, `_count`).
- `t` is at most 420 seconds before and at most 300 seconds after the server's clock (the phone
  rounds it down to 5 minutes and sends within a minute, so an honest report is at most 6 minutes
  "old" with a correct clock; a phone whose clock is more than a minute slow loses the end of each
  5-minute slot. A captured report can be replayed for 7 minutes at most).
- The feature is in the index of the reportable roads of that map version and region: motorways
  and trunk roads that are not links, with their number of segments, one-way and motorway flags
  (`Roads`, made by `roads_index.build`). `b` is within the feature, a one-way road is not reported
  in reverse, and the report covers at most 350 segments (twice what a phone's stretch covers; see
  [Caps on memory and on forged senders](#caps-on-memory-and-on-forged-senders)).

Only the first check gives `400` and only the second `429`. A report that passes both but fails the
third or the fourth is answered `204` and not used. The server knows which map versions and regions
have an index from `roads/manifest.json`, which `rematch` writes next to the indexes; it reads it at
start, and again at the first report 10 minutes or more after the last reading (`INDEX_RETRY_S`), and takes at most 1,000 regions (`MAX_INDEX_ENTRIES`;
a larger manifest is refused, and then no region is known). A report for a region that is not
listed costs nothing: no request to the bucket, nothing kept. A listed index is read at its first
report and kept. Also answered `204` and not used: a report that arrives while the index of its
region is being read by another request, and one for a listed region whose index is missing or
unreadable (it is read again 10 minutes later).

### Who sent it

The sender is the address the request came from: an IPv4 address, or the /64 network of an IPv6
address, since a home or a phone has a whole /64 (or more) to itself: all addresses of one IPv6 /64
are one sender. A customer given a larger prefix (a /56 or /48) can still be 256 or 65,536 senders. An IPv6 address that stands for an IPv4 address (`::ffff:1.2.3.4`) is that IPv4
address, and two spellings of one address are one sender. Behind a proxy on the same machine, and
only with `--trust-forwarded` and a request from the loopback address, the address is the last
entry of `X-Forwarded-For`, the one that proxy appended; an entry that is not an address counts as
the proxy's own (`report_server.sender_address`).

The address is used for one thing: `Aggregator.add` makes a sender of it, the first 16 bytes of
SHA-256 of a salt and the address in that form (`2001:db8:1:2::/64`, `203.0.113.7`). The salt is
16 random bytes (`os.urandom`), held in memory only, and replaced at the first report or state after
09:00 UTC every day; then all evidence and all rate counters are dropped too, so that nobody counts
twice across the change. The address itself is not stored anywhere; it exists while the request is
handled. The hash is in memory only: with an evidence entry until the state after 15 minutes from
the sender's first report on that segment drops it (16 minutes at most), with the rate counter until
a report after its 5-minute window clears it, and never after the next salt change. "The address"
below means the same: the IPv4 address or the IPv6 /64.

### When a stretch becomes a jam

For every segment and direction the server keeps one entry per sender: when it first reported that
segment and the group of its latest report (`Aggregator.add`). A later report of the same sender
changes the group of its entry, not its age: the entry lapses 15 minutes after the sender was first
seen there, however often it reports, and a report after that starts a new entry. On a road that is
not a motorway, `G2` and `G3` are no evidence either way: such a report is not kept and does not
replace the sender's entry (it still counts towards the rate limit). There `G0` and `G1` are a jam
and `G4` and `G5` are free, because on trunk roads with traffic lights a wait at a red light looks
like a moderate slowdown, and a slow car behind a light should not clear a jam either.

`Aggregator.state` drops the entries first seen more than 15 minutes ago. A segment is a jam if

1. at least three senders left on it report a jam (`G0`–`G3`), and
2. of the three senders first seen there most recently, the middle group is a jam; that group is
   the one published.

So one sender can neither raise a jam nor clear one, and two cannot hold one against everybody
else, except for a short time every 15 minutes: when their entries lapse, their next reports start new ones and they are the newest until two more new senders arrive (about a minute with a new sender every 30 seconds). A sender that repeats its report does not become "more recent". Examples, on a
motorway:

- Two senders report `G0` and one `G5`: no jam (only two report a jam).
- Three report `G1`: a jam. If the same three then report `G5`, it is cleared. If instead one new
  sender reports `G5`, it stays (`G5`, `G1`, `G1`); a second new sender reporting `G5` clears it.
- Two senders that repeat `G5` every 5 seconds do not keep a stream of new senders reporting `G1`
  from making a jam, and two that repeat `G0` do not keep a jam against new senders reporting `G5`,
  except for a short time every 15 minutes: when their entries lapse, their next reports start new ones and they are the newest until two more new senders arrive (about a minute with a new sender every 30 seconds).
- On a trunk road, three `G1` and then two other senders reporting `G2`: still a jam.

A jam is shown while at least three agreeing senders were first seen within the last 15 minutes. It
is not kept beyond that: with few drivers, three reports spread over 14 minutes give a jam for a
minute, and three within a minute give one for 15 minutes.

### Caps on memory and on forged senders

Senders are anonymous, so the caps cannot tell an honest phone from a forged one. They are set to
about twice what a phone that follows [When a report is sent](#when-a-report-is-sent) can reach, so
that they never cut an honest phone and bound what a forged sender can do:

- **Segments in one report: 350.** A report covers the segments from the first to the last
  position of one stretch. A stretch is cut once it reaches 2,000 m, and a step between two
  positions is at most 10 s at 70 m/s, so it is shorter than 2,700 m. Measured on the motorways
  and trunk roads (not links) of the four Minnesota map files of version 261110, 11,548 km with
  111,774 segments: the most segments any 2,700 m of one road covers is 175 (on MN 210, 60
  segments per km). Twice that is 350.
- **Live entries of one sender: 1,600.** An entry lives 15 minutes from the sender's first report
  on its segment, so a phone holds the segments it reported in the last 15 minutes. At 137 km/h
  (85 mph, the highest speed limit in the US) that is 34.3 km of road. The densest road with at
  least 34 km of it in those map files (US 12) has 22.7 segments per km, so 34.3 km of it is 778
  segments; the average is 9.7 per km. Twice 778 is about 1,600. A sender that has 1,600 gets no
  new entries; the group of its existing ones is still updated.
- **Live senders of one segment and direction: 16.** Rule 2 above looks at the three newest only.
  When a 17th sender comes, the fourth newest gives way: not the oldest, which would come back as
  the newest at its next report, the way a sender whose entry lapsed does, and so outvote new
  senders.
- **Entries in all: 200,000.** When the table is full, the sender with the most entries gives up
  its oldest one for the new entry; of senders with as many, the last to reach that many. So a
  flood cannot lock honest senders out, and it churns its own entries, not theirs: a phone holds
  at most 778, an address of the flood up to 1,600 (the bound is under "Known limits").
- At most 50,000 senders are rate counted at a time; while that is full, a report of a new sender
  is answered `204` and not used.

The memory this takes is bounded by the caps. The worst case, measured with `tracemalloc` on
Python 3.14: 200,000 entries, each on a segment of its own and of a sender of its own, with a rate
entry for every sender (four times more than the 50,000 the table holds), is 178 MiB; writing the
state needs no copy of the evidence, so that is also the peak. The unit's `MemoryMax=256M` leaves
the rest for the interpreter, the road indexes and the threads that serve the requests (see
[TRAFFIC_SERVER.md](TRAFFIC_SERVER.md#crowd-reports)).

### What is written

Once a minute `report_server.write_state` writes the jams as `crowd/state.json` to the private bucket
(or to `--state-dir`), also when there are none: its time is the server's sign of life. Nothing is
written when the server stops. The file has the stretches and their groups, and nothing about who
reported them:

```json
{"version":1,"made":1795917185,"regions":{"261110/US_Minnesota_Minneapolis":[[2192,0,19,0,1]]}}
```

A row is feature id, first segment, number of segments, direction (0 forward, 1 reverse) and group.
This one is from the run on the Mac on 2026-11-28 in [TRAFFIC_SERVER.md](TRAFFIC_SERVER.md#crowd-reports):
three simulated senders reported `G1` on 19 segments of MN 7.

What it does show: a stretch is in it only while at least three senders agree on a jam, and it
appears in the first state after the third agreeing sender, so the state, and a publishing cycle
later the public traffic file, show to the minute when a stretch got its third agreeing sender and
that at least three agreed, and when it ends or changes group: 15 minutes after an agreeing sender
first reported it, or when newer senders reported otherwise. They do not show how many more did,
nor who.

The private bucket keeps an overwritten object for 7 days (Cloud Storage soft delete,
`retentionDurationSeconds: 604800`, on both buckets of the project). So the project keeps a
minute-by-minute history of the crowd jams for a week: every state of the last seven days, with
the segments, groups and times above and no sender data. Who can read the private bucket's
objects (its IAM policy, read 2026-11-28): the project's owners and editors (`legacyBucketOwner`,
`legacyObjectOwner`), its viewers (`legacyObjectReader`), the publisher's service account
(`roles/storage.objectUser` on the whole bucket) and the report server's (`objectUser` under
`crowd/`, `objectViewer` under `roads/` and `deploy/`). Project editors include Compute Engine's
default service account, which has the project role Editor. A soft-deleted version is read by
restoring it, which needs more than reading; which of these roles may restore was not checked.

The publisher reads it (`crowd.usable_runs`): a state larger than 1 MiB, older than 5 minutes or more
than a minute ahead of its clock is not used, so a stopped report server takes its jams with it five
minutes after its last state, plus up to one publishing cycle. `runs.merge_crowd` puts the jams into the
traffic files with the crowd flag (see [TRAFFIC.md](TRAFFIC.md#the-file-regiontraffic)), only on
segments the official feed says nothing about: where the feed has a value, it stands.

### What is never kept or logged

- In normal operation the server logs its start and stop, a line when it first reads the road
  manifest or the manifest's condition changes (missing, malformed, read again), and once an hour
  one line of totals since the line before: reports taken, used, answered `429`, for an unknown
  region or map version, unused for other reasons, and the evidence entries, senders with evidence
  and rate-counted senders at that moment (`report_server.log_totals`). Numbers only, an hour
  apart, so that on a quiet night a line does not time a single report.
- No address, request line, header, path or body is logged, printed or answered: the HTTP server's
  own messages, which name the peer, are silenced (`log_message`, `log_error`), a broken connection
  is logged by the type of the exception only (`handle_error`), and so is every other failure that
  could hold something of a request (only a failed write of the state is logged with the store's
  text, which names `crowd/state.json`).
  The server keeps no access log.
- No report is stored: the evidence is in memory, per segment and sender hash, and goes with the
  process. A restart starts empty.
- The state in the bucket has no sender and no hash. What it shows about the reports is under
  [What is written](#what-is-written).

### Known limits

- One person with several addresses is several senders, and can make a jam alone with three. The
  caps bound how much, not whether: three addresses make a jam of at most 1,600 segments, which is
  about 165 km of road at the average density of 9.7 segments per km, or 27 km of the densest
  stretches (60 per km), on any motorway or trunk road the official feed says nothing about. They
  can keep it as long as they like by sending again every 15 minutes. With 3n addresses it is n
  times that. Two addresses clear any crowd jam. This comes with anonymous reports: without
  something that ties a report to a real phone (the anonymous tokens of the design), nothing on
  the server can tell three forged senders from three phones. Counting an IPv4 /24 as one sender
  would not help: it would mostly merge honest phones behind a carrier's addresses, and an
  attacker can rent addresses in different /24s.
- A flood of senders can keep the table full with 125 addresses (125 × 1,600 = 200,000), but not
  freeze the crowd or shorten honest evidence cheaply: a full table takes from the sender with the
  most entries. A sender holding k entries loses one only when every other sender holds fewer, so
  that n (k − 1) + k ≥ 200,000 with n addresses: n ≥ (200,000 − k) / (k − 1). For a phone that
  reported one stretch of 10 segments that is 22,222 addresses; of 100 segments, 2,020; at the most
  a phone can hold, 778, still 257. A sender with 1 entry never loses it to a full table, and one
  with 2 only to 199,998 addresses. Each further entry needs the addresses for k − 1, k − 2, ….
  The cost to the server: O(1) for the choice, and the entry is taken out of the sender's list of
  at most 1,600 (usually its first). Below that bound the flood's entries only replace each other:
  tested with 125, 500 and 2,000 addresses at the rate limit (at 1/50 of the caps, and at full size
  with 125 and 500), honest entries lived their 15 minutes and the honest jam came as without the
  flood. A sender at the cap of 1,600, such as many phones behind one carrier address, is the first
  to give up entries.
- Several phones behind one address (a carrier's shared address, one Wi-Fi) are one sender, with
  one rate limit and one cap of 1,600 entries. The development server is reachable over IPv4 only,
  so phones on IPv6-only mobile networks arrive through their carrier's NAT64, many behind one IPv4
  address: on such carriers this is the common case, not an edge.
- Whoever shares an address with a reporting phone can tell how much of the rate limit is left: its
  own reports get `429` sooner.
- A restart of the report server (an update, a reboot, a crash) drops all evidence: every jam then
  needs three senders again.
- The server sees the address while it handles the request, and whatever runs in front of it (the
  proxy, the host) sees it too. That nothing is kept is a property of this code and of how it is
  run, not something the phone can check.
- The salt is in the server's memory: someone with access to that memory could test addresses
  against the hashes of the day.
- A report for a region whose road index another request is reading at that moment is not used:
  once per region after the server starts. A listed region whose index is missing or unreadable is
  unknown for 10 minutes; its reports are not used for that long. A new region or map version counts
  from the first reading of the manifest after `rematch` listed it: up to 10 minutes. Without a
  manifest no report is used.
- A store error at the first reading of the manifest, as at a start before the network is up,
  leaves no regions for 10 minutes: the next reading is at the first report 10 minutes later.
- A reading of the manifest or of an index can briefly hold up other reports: the server reads
  them while handling a report, and when a deadline falls between the handler's lookup and the
  aggregator's, the read happens while the reports' lock is held, so every report and the state
  wait for it (up to the store's timeout). It is rare, with a chance every 10 minutes.

### Where it runs

On one small virtual machine of Google Cloud (Compute Engine, `us-central1`, Iowa), since
2026-11-28, at `https://greenlight.syntroit.com/` since 2026-11-30 (`TRAFFIC_REPORT_BASE_URL` in
`private.h` of this fork; before, a development name at sslip.io, which no longer answers).
[TRAFFIC_SERVER.md](TRAFFIC_SERVER.md#running-it-as-a-service-1) has the setup, and
`tools/python/traffic_server/deploy/gce/README.md` every command that made it.

- **In front:** Caddy, on the same machine, ends TLS and passes `POST /report` to the server, which
  listens on the loopback address only. Caddy writes no access log. Its own log keeps only the
  lines about the certificate, is kept in memory only, and has no phone's address. Until the log
  was narrowed to those lines on 2026-11-28, it also had the addresses of the certificate
  authority's validators when the certificate was issued; no other addresses. Caddy is the only
  proxy: no CDN, no load balancer.
- **The name:** `greenlight.syntroit.com`, an A record in the operator's own domain (DNS at the
  registrar). Whoever controls that domain's DNS could point the name at another machine and get a
  certificate for it there. Without the instance metadata key `traffic-host` the VM falls back to
  `<address with dashes>.sslip.io`, a name of a free DNS service, for development only.
- **What Google, as the host, can see:** the address of every request at the network level (its
  network carries the packets to the VM; the TLS content it does not see in transit), and the VM's
  disk and memory, which it runs. Flow logs, firewall logging and data-access audit logs are off,
  and the VM cannot write to Google's logging. What Google keeps of its own network is its business
  and not something this setup can check.
- **What we keep:** nothing of a request. The evidence is in the server's memory and gone at a
  restart; `crowd/state.json` in a private bucket has only the jams (segments and groups) and the
  time it was made, and the bucket keeps its overwritten versions for 7 days (above). The VM's
  journal has the hourly totals (numbers only).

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
  jam: it can give one `G0` report. The server keeps a stretch only when three senders report it,
  which bounds this.
- `TRAFFIC_REPORT_BASE_URL` is `https://greenlight.syntroit.com/` in this fork since 2026-11-30; sharing
  is still off until the user turns it on.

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
