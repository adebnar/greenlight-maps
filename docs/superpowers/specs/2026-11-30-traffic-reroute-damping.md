# Traffic: a traffic update keeps the route unless a new one is clearly better

Addendum to `2026-11-27-traffic-design.md` ("To stop flapping, a traffic update only replaces the
active route when the new one saves a meaningful amount of time (default 3 minutes or 10 %, whichever
is larger) or the current one is closed"). Andrew, 2026-11-30: "You can pick the order"; the choices
below are mine.

## What is wrong today

A traffic file arrives about once a minute per region. Each one calls
`RoutingSession::RebuildRouteOnTrafficUpdate()`, which rebuilds the route from the current position
and replaces the active route whatever the result. While following a route this means, every minute
and even when the route is the same: the voice says "recalculating" (`m_routingRebuildCount` grew),
turn notifications and speed cameras are reset, the route line is removed and drawn again, the
completion percentage drops (the passed distance is not carried over as it is off route), and a crowd
report in progress is paused.

## The rule

```cpp
// namespace routing
bool ShouldReplaceRouteOnTraffic(double oldRemainingSec, double newTotalSec, bool oldClosed, bool newClosed)
{
  if (oldClosed != newClosed)
    return oldClosed;
  return oldRemainingSec - newTotalSec >= std::max(180.0, 0.1 * oldRemainingSec);
}
```

- `oldRemainingSec`: the time left on the current route under the new traffic.
- `newTotalSec`: the time of the route just calculated.
- closed: a remaining real segment is `SpeedGroup::TempBlock` in the new traffic. Both routes are
  looked up the same way (not by the colours baked into the new route), so a closure at the
  destination does not make the route flap. Both closed: the time rule.

It applies only to a rebuild caused by a traffic update while following (`m_isFollowing` and state
`OnRoute` when the request is made, and a valid route in state `OnRoute` when the result arrives).
Route preview, a route not started and an off-route rebuild behave as before. A result that arrives
in state `RouteFinished` installs nothing. Only the car router is traffic sensitive
(`IndexRouter::IsTrafficSensitive`): the route of another one is neither recalculated nor rescaled.

## When the route is kept

Nothing the driver can notice happens except what the traffic changed: no state `RouteRebuilding`,
no count of rebuilds (so no "recalculating"), no reset of turn notifications or cameras, the rebuild
callback is not called. The kept route takes the new traffic: the colour of each remaining segment
and its times, so the arrival time follows. It takes it when the update arrives, before the route
is calculated: a calculation that fails or is superseded by the update of the next region never
reports back (`AsyncRouter` calls back only for `NoError` and `InternalError`). The route line is
drawn again only if a colour changed, and only the line: the marks of the route stay (the one of a
speed camera is created once per camera and would not come back).

The time of a remaining segment under new traffic is its baked time scaled by
`F(new group) / F(old group)`, `F` being the car estimator's factor for the arrival time (the traffic
factor times the 1.8 the estimator applies to every known group but `G5`; `TempBlock` as `G0`). This
is exact for the segment weight and ignores time-dependent speeds, which is small against the
threshold. It also scales the penalties baked into the time of a segment, which is not always small
(see "Known and accepted"). It is reversible, so repeating it does not drift.

## When the route is replaced

What happens today, in the same order (state `RouteRebuilding`, the count, `AssignRoute`, the rebuild
callback), plus the passed distance carried over as the off-route rebuild does.

## Changes

1. `libs/routing/edge_estimator.{hpp,cpp}`: `double GetCarTrafficEtaFactor(traffic::SpeedGroup)`,
   including the 1.8, used by `CarEstimator` for the ETA purpose so the two cannot diverge.
2. `libs/routing/index_router.cpp` (about 2007–2018): the traffic of a route segment is looked up
   after `ConvertToReal`, so the first and last segment of a leg have the colour their time was
   priced with (today they are `Unknown`).
3. `libs/routing/route.{hpp,cpp}`: `UpdateTraffic(fromIdx, getter)` rewrites the colours and the
   cumulative times from `fromIdx` on and says whether a colour changed; the const
   `IsClosedByTraffic(fromIdx, getter)` says whether a segment from `fromIdx` on is closed.
4. `libs/routing/routing_session.{hpp,cpp}`: on a traffic update while following,
   `RebuildRouteOnTrafficUpdate` first calls `UpdateTraffic` on `*m_route` and on `m_lastResult`'s
   active route (two copies; the second is drawn), under a `TrafficStash::Guard`, and a new "route
   traffic changed" callback if a colour changed. Then it asks for the route through a private
   `RebuildRoute` with `bool dampTraffic`, captured by value in its result lambda (a member flag
   would be wrong when an off-route rebuild supersedes the request): no `SetState`/count up front.
   On a valid result `ShouldInstallTrafficRoute` decides by the rule, with
   `GetCurrentTimeToEndSec()` as the time left and both closed flags looked up at that moment;
   replace → as above. `SetNumMwmIds(std::shared_ptr<NumMwmIds>)` gives the session what it needs
   to look a `routing::Segment` up in its traffic (without it a traffic update replaces the route as
   before); a getter for tests, as `AssignRouteForTesting`.
5. `libs/map/routing_manager.cpp`: `SetNumMwmIds` in `Init`; the new callback removes the drape
   subroutes of the route and adds the active route again (`RedrawRouteLine`), without the
   `RemoveRoute`/`InsertRoute` pair that clears the mark groups.
5a. `libs/routing/index_router.hpp`: `IsTrafficSensitive()` is true for the car only.
6. `docs/TRAFFIC.md`: the sentence "A change of the traffic on an active route rebuilds the route".

## Known and accepted

- A route calculation still runs for every update; only its result is used differently.
- After a discarded result the router's memory of the last route is the discarded one; a later
  off-route rebuild that adjusts to the previous route may join to it. Valid, not "back to my route".
- The new time is from the position of the request, the old from the moment of the decision: a
  small bias towards keeping.
- Route preview still redraws its alternatives on every update.
- The 120 s U-turn penalty of the car estimator is baked into the time of the segment after the
  U-turn and is scaled with it: `Unknown` → `G0` makes it 2,700 s. A followed route with a U-turn
  onto a segment that gets jammed can look far worse than it is and be replaced. The same holds, on
  a smaller scale, for the turn penalties onto and off service roads.
- Between a replacement and the next position the state is `RouteNotStarted`: a traffic update in
  that window is not damped.

## Tests

1. The rule: 179 s keeps and 180 s replaces on a short route; on a 2 h route 719 s keeps and 720 s
   replaces; old closed and new open replaces whatever the times; old open and new closed keeps; both
   closed uses the times; a slower new route keeps.
2. `UpdateTraffic`: `G5` → `G0` scales only the segments from `fromIdx`, times stay increasing,
   `G0` → `G5` restores the first times; `IsClosedByTraffic` counts only the segments from its index.
3. `GetCarTrafficEtaFactor`: `TempBlock` = `G0` = 22.5; `Unknown` = `G5` = 1.
4. Session, kept: following and on the route, the router returns a route 60 s faster, a traffic
   update arrives: the route object is the same, the rebuild callback was not called, the state was
   never `RouteRebuilding`, no "recalculating".
5. Session, replaced: the same with 600 s faster; and with a closed segment on the old route only.
6. The existing traffic tests of the session still pass or are adjusted with the reason stated.
7. Session, at once: with the calculation held back, failed or superseded the kept route has the
   new colours and times; a repeated update does not drift; no colour change, no callback; a result
   at the destination installs nothing; the route of a traffic insensitive router is left alone.
