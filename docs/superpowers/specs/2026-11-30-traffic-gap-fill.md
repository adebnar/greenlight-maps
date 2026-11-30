# Traffic server: a station without data takes the value between its neighbours

Addendum to `2026-11-27-traffic-design.md` (Project 2, "fill gaps between stations"). Andrew,
2026-11-30: "You can pick the order"; the choices below are mine.

## What was measured (Minneapolis, map 261110, Monday 08:36–08:45 CST)

- The matching is not the problem: 91.7 % of the motorway length is matched; the holes between two
  matched stretches of one road are 24, 22.9 km (1.6 %).
- The feed is: about 280 of 1,745 matched stations had no speed, 277 of them in all three samples
  (in the feed, a `sample` without attributes). That is 170 km, 12.6 % of the matched motorway;
  141 stretches (100 km) lie between two coloured ones, most 0.2–1 km long: one station's stretch.
  `runs.build_runs` leaves such a station's segments out.
- Of the dead stations, 163 (83.5 km of motorway) have a station with a value on both sides within
  2 km on the same corridor, 16 more (14.9 km) within 3 km; 58 have one on one side only, 44 none.

## The rule

A station that has road segments and no speed in this cycle gets an estimate if, along its corridor,
the nearest station with a speed upstream and the nearest downstream are each at most `FILL_MAX_M`
= 2,000 m away, with no break of the corridor in between. Both sides are required: one side says
nothing about where a jam ends, and no value is better than a guess.

The estimate is the fraction of the limit, interpolated by distance:
`f = (f_up × d_down + f_down × d_up) / (d_up + d_down)` with `f_x = speed_x / limit_x`; the station's
segments get `speed_group(f × limit, limit)`. A dead station between two dead ones is estimated from
the same two stations with a value, if both are within the 2,000 m.

Priority per segment: a measured value of the feed, then a crowd value, then the estimate. A closure
still wins over everything. An estimate is published like any value; the file format does not mark
it. `docs/TRAFFIC_SERVER.md` says that a stretch may be estimated from the stations around it.

## Where

- **Matching** (`matcher.py`, at rematch time): the match file gains, per station, its neighbours on
  the corridor: `"near": [[<station id upstream>, <metres>] or null, [<downstream>, <metres>] or
  null]`, metres along the line through the corridor's nodes. Only stations on the road itself (the
  ones that have segments) are neighbours; stations on entrance and exit nodes are passed over, with
  their distance counted. Two nodes farther apart than `max_gap_m` break the chain (as they break the
  corridor). A match file without `near` is read as before and nothing is estimated: the publisher
  must work with the files in the bucket until the next rematch.
- **Publisher** (`runs.py`): after the measured runs and the crowd merge, the estimates fill
  segments that still have no value. The log line of a cycle gets `filled_stations` (how many
  stations were estimated, all regions).
- No change in the app.

## Not in it

Holes of the matching itself (a road graph fill for holes of at most 2 km between two matched
stretches of one ref would add about 16 km of motorway) — a later step. A longer reach. Estimating
from one side.

## Tests

1. Matcher: a corridor of four stations in a line gives each its neighbours and distances; an
   entrance-node station between two is passed over and its distance counted; a node gap over
   `max_gap_m` gives `null` on both sides of the break; `to_json`/`from_json` round-trip `near`; a
   file without `near` loads.
2. Rule: a dead station between 30 mph and 60 mph (limit 60) at equal distances is 45 mph's group;
   at 500 m and 1,500 m it leans to the nearer; limits that differ use each station's own fraction;
   one side only, or one side at 2,001 m: nothing; two dead in a row between two alive within
   2,000 m: both estimated; the chain stops at a break.
3. Priority: a segment with a measured value keeps it; a crowd value on a dead station's segment
   stands and the estimate fills only the station's other segments; a closure on an estimated
   segment closes it.
4. No dead station, or a match file without `near`: the traffic file is byte for byte what the
   code before this change writes (the recorded cases in the existing tests).
5. `filled_stations` is in the log line and counts stations, not segments.

## Later the same day: holes of the matching across features

`matcher._bridge` fills the segments between two stretches of one corridor that lie on different
features (the rule is in `docs/TRAFFIC_SERVER.md`, "The line through the nodes is not the road").
Measured on map 261110: 239 segments, 11.6 km (motorway 9.5 km), none lost, none with another station.
Less than the 16 km estimated above: holes at the end of a corridor, at a break of its nodes, on a
road of another ref and without a station in reach are left as they are.
