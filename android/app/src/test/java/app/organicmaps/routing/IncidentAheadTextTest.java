package app.organicmaps.routing;

import static org.junit.Assert.assertEquals;

import android.app.Application;
import android.content.Context;
import app.organicmaps.sdk.routing.IncidentAhead;
import app.organicmaps.sdk.util.Distance;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34, application = Application.class)
public class IncidentAheadTextTest
{
  private static final Distance KM_2_1 = new Distance(2100.0, "2.1", (byte) Distance.Units.Kilometers.ordinal());
  private static final Distance FT_800 = new Distance(243.84, "800", (byte) Distance.Units.Feet.ordinal());

  private static String text(IncidentAhead incident)
  {
    final Context context = RuntimeEnvironment.getApplication();
    return NavigationController.incidentAheadText(context, incident);
  }

  @Test
  public void kindDistanceAndLanes()
  {
    assertEquals("Crash in 2.1 km • Right lane blocked",
                 text(new IncidentAhead(IncidentAhead.Kind.Crash, KM_2_1, "Right lane blocked", false)));
    assertEquals("Stalled vehicle in 800 ft • 1 of 3 lanes affected",
                 text(new IncidentAhead(IncidentAhead.Kind.Stall, FT_800, "1 of 3 lanes affected", false)));
  }

  @Test
  public void lanesNotKnown()
  {
    assertEquals("Hazard in 2.1 km", text(new IncidentAhead(IncidentAhead.Kind.Hazard, KM_2_1, "", false)));
  }

  @Test
  public void closureSaysRoadClosed()
  {
    assertEquals("Roadwork in 2.1 km • Road closed",
                 text(new IncidentAhead(IncidentAhead.Kind.Roadwork, KM_2_1, "All lanes blocked", true)));
  }
}
