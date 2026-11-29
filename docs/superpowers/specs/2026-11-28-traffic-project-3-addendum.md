# Traffic, Project 3 (crowd reports) — addendum to the design

The design is `2026-11-27-traffic-design.md`, section "Project 3 — crowdsourced reports (approach C)".
It stands. This records what changed between its approval and the start of Project 3, and fixes
the interface between the phone and the server so that the two can be built separately.

## What changed since the design

1. **No segment keys on the server.** Format 2 removed the list of all road segments. Reports are
   checked against the exported roads of the map file (`traffic_tool --dump_roads`): the feature
   must be there and the segment indices must be inside it. The exported roads are the trunk,
   primary and secondary roads, link roads included, so the server's check accepts links too. The
   phone is stricter: it sends only for motorway and trunk roads that are not links (item 4), and
   nothing for other roads. (My call.)
2. **Traffic files are dated** (format 3). A crowd-derived state needs no expiry of its own on the
   phone. The server publishes a crowd jam while at least three agreeing senders were first seen
   within the last 15 minutes, not until 15 minutes after the last confirming report as the design
   had it (corrected 2026-11-28, see "3B decisions"): with few drivers a jam may show only briefly.
3. **Hosting** (Andrew, 2026-11-28): the report endpoint runs on a small VM in Google Cloud, in the
   free tier (e2-micro). It is a server we control: no access log, no request log, reports only in
   memory. Traffic files stay in the bucket and the publisher stays on Cloud Run.

4. **Motorways first.** On roads with traffic lights a wait at a red light looks like a jam to the
   rule "clearly slower than free flow". In 3A the phone reports for motorway and trunk roads only
   (not links). Primary and secondary roads follow when the phone can tell the two apart. (My call.)
5. **A speed limit is needed.** The phone has no free-flow speed of a road, only its speed limit
   where the map has one. As on the server, the limit stands for free flow; a stretch without a
   limit is not reported. (My call.)

## Shape

```
phone ──POST /report──▶ report server (VM, in memory) ──crowd state, once a minute──▶ private bucket
                                                                                        │
phone ◀──<Region>.traffic── public bucket ◀── publisher (Cloud Run): feed + crowd state ┘
```

- The report server holds the reports, counts distinct senders and rate-limits, all in memory. Once
  a minute it writes the stretches that passed the threshold — and nothing about who reported —
  to `crowd/state.json` in the private bucket.
- The publisher merges that state into the traffic files: a crowd stretch gets the crowd flag of
  the file format; a closure of an official feed wins; otherwise the newer evidence wins. A crowd
  state file older than five minutes is ignored (the report server is down).
- The existing alert is unchanged. The report server gets its own sign of life in the state file.

## The report, on the wire

`POST <report base URL>/report`, `Content-Type: application/json`, one report per request:

```json
{"r": "US_Minnesota_Minneapolis", "v": 261110, "f": 48213, "a": 4, "b": 9, "d": 0, "g": 1, "t": 1795881600}
```

| Key | Meaning |
| --- | --- |
| `r`, `v` | Region and map version |
| `f` | Feature id |
| `a`, `b` | First and last segment index, `a` ≤ `b` |
| `d` | Direction: 0 forward, 1 reverse |
| `g` | Observed speed group, 0–5 (`G0`–`G5`) |
| `t` | Time in seconds since 1970 UTC, rounded down to 5 minutes |

Nothing else is in the body, and the request has no cookies and a fixed, generic user agent.
The server answers `204` to anything it could parse, whether or not it used it, so that an answer
says nothing; `400` to what it could not parse; `429` over the rate limit. The phone does not retry.
A report may still arrive twice, and the reports of one drive may arrive in driving order; the
server must not rely on either.

## Two plans

- **3A, the phone**: deciding what to report (pure logic, tested without a phone), wiring it to
  navigation, sending, the switch and its explanation, behind a compile-time switch and with the
  report URL as a setting. Done when a simulated normal drive sends nothing and a simulated jam
  sends reports with exactly the fields above, to a report server running on the Mac.
- **3B, the server**: the report endpoint, validation, the threshold of *k* senders, the crowd
  state file, the merge in the publisher, and the VM. Done when three simulated phones raise a jam
  on the map and it clears after they pass at speed.

3A comes first: it fixes what a report is in practice.

## 3B decisions (2026-11-28)

- **Trunk roads report** (Andrew). Many of them have traffic lights, and a wait at a light looks like
  a moderate slowdown. So on roads that are not motorways `G0` and `G1` are a jam, `G4` and `G5` are
  free, and `G2` and `G3` are no evidence either way: not stored and not replacing the sender's entry
  (Andrew, 2026-11-28, after the final review; before, they counted as "free", so a queue behind a
  light could clear a jam and a half-`G1`, half-`G2` jam flickered). The road export tells motorways
  from trunk roads for this.
- **What the server checks a report against**: an index of the reportable roads of the map file
  (motorway and trunk, not links: feature id, number of segments, one-way, motorway), made from the
  road export and kept in the private bucket. Stricter than item 1 above: links are not accepted.
  Which (map version, region) pairs have an index the server learns from `roads/manifest.json`,
  which `rematch` writes; it reads it at start, and again at the first report 10 minutes or more
  after the last reading, so a report naming any other
  region costs nothing (after the final review: before, made-up names could fill the table of
  regions and keep the real ones out).
- **When a stretch is a jam** (as built after the final review, Andrew 2026-11-28): per segment one
  entry per sender, ordered and aged by when the sender was first seen there; a later report changes
  its value only, and it lapses 15 minutes after first seen. A segment is a jam iff at least three
  live senders report a jam (`G0`–`G3`) and the middle value of the three newest by first seen
  (whatever they report) is a jam; that value is published. So one sender can neither raise nor
  clear a jam, and two persistent senders repeating every 5 seconds cannot outvote a stream of new
  ones (the first version ranked by the latest report, which let them), except for a short time every 15 minutes: when their entries lapse, their next reports start new ones and they are the newest until two more new senders arrive (about a minute with a new sender every 30 seconds). No hysteresis: a jam is shown while three agreeing senders
  were first seen within 15 minutes, and not longer (review question B, not built).
- **Merge**: where the official feed has a value for a segment, it stands; crowd jams fill the
  segments the feed says nothing about. (My call; simpler than "the newer evidence wins", and a
  detector measures now.)
- **Salt**: replaced once a day at 09:00 UTC, with all evidence dropped, so that no sender is counted
  twice across the change. (My call.)
- **Built beyond the above** (Tasks 2–4): caps on memory — 2,000 evidence entries per sender and
  200,000 in all, 50,000 rate-counted senders, at most 512 segments per report; the publisher
  ignores a crowd state over 1 MiB or more than a minute ahead of its clock, and leaves the crowd runs
  out of a file whenever they could make it fail. After the final review: a sender is an IPv4
  address or an IPv6 /64; a report whose `t` is more than 420 s old is not used (it was 900); the
  server logs one line of totals an hour, and an alert fires when the publisher found no usable
  crowd state for 10 minutes. See TRAFFIC_REPORTS.md.
- **Host name**: `<address>.sslip.io` with an automatic certificate for development; a domain before
  release. The development URL is not built into the app.

## After the security audit (2026-11-29)

The audit of the fork's additions (at `12594d3d79`) found the server side open to forged senders
and to many slow clients, and the VM willing to run code that the publisher's account could
replace. Changed since, in `tools/python/traffic_server` (the app's findings are another change):
the caps of the evidence come from the phone's rules, at about twice what a phone reaches — 350
segments per report (175 measured in 2,700 m of the densest road) and 1,600 live entries per sender
(778 in 15 minutes at 137 km/h) — a segment keeps 16 senders (the fourth newest gives way), and a
full table replaces its oldest entry instead of refusing new ones, so a flood can no longer freeze
the crowd for everyone. Three forged addresses can still make a jam of up to 1,600 segments
(about 165 km of road at the average density), which anonymous reports cannot prevent; IPv4 /24s
are not merged, since that would mostly merge honest phones. The report server takes at most 32
requests at a time (`503` beyond), 5 s and 96 KiB per request, and Caddy reads a body whole before
it passes it on; the worst case of its memory is 151 MiB of evidence plus 4.5 MiB of requests. The
samples feed is read like the incidents feed (a deadline of 10 s, 1 MiB and 2 MiB unpacked) and
parsed without a tree; the feeds follow redirects only on their own host. The VM installs only a
tarball whose SHA-256 is in its instance metadata, from a bucket only the operator writes. The
operator's steps, and the base image and Caddy key that are still not pinned, are in
`tools/python/traffic_server/deploy/gce/README.md`; the limits and what remains exposed in
TRAFFIC_REPORTS.md and TRAFFIC_SERVER.md.

## Open, to be settled in 3B

- The VM needs HTTPS and so a host name; there is no domain yet. A name of a free DNS service that
  maps to the IP address is enough for development; a domain is needed before release anyway.
- Whether the free tier covers the VM's external IP address is to be checked when it is set up.
