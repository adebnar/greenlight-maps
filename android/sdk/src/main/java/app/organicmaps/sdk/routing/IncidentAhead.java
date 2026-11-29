package app.organicmaps.sdk.routing;

import androidx.annotation.Keep;
import androidx.annotation.NonNull;
import app.organicmaps.sdk.util.Distance;

// The nearest traffic incident on the route ahead during car navigation.
// Called from JNI.
@Keep
@SuppressWarnings("unused")
public final class IncidentAhead
{
  // Named as native traffic::IncidentKind; JNI looks the constants up by name.
  public enum Kind
  {
    Crash,
    Stall,
    Roadwork,
    Hazard
  }

  @NonNull
  public final Kind kind;
  // Along the route, formatted in the user's units.
  @NonNull
  public final Distance distance;
  // Which lanes are blocked, localized, e.g. "Right lane blocked"; empty if not known.
  @NonNull
  public final String lanes;
  public final boolean closesRoad;

  public IncidentAhead(@NonNull Kind kind, @NonNull Distance distance, @NonNull String lanes, boolean closesRoad)
  {
    this.kind = kind;
    this.distance = distance;
    this.lanes = lanes;
    this.closesRoad = closesRoad;
  }
}
