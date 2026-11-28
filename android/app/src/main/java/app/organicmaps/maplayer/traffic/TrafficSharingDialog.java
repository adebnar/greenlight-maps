package app.organicmaps.maplayer.traffic;

import android.content.Context;
import android.view.LayoutInflater;
import androidx.annotation.MainThread;
import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.appcompat.app.AlertDialog;
import app.organicmaps.R;
import app.organicmaps.sdk.maplayer.traffic.TrafficManager;
import app.organicmaps.sdk.util.Config;
import com.google.android.material.dialog.MaterialAlertDialogBuilder;

/**
 * Turns the sharing of anonymous speeds on at the user's request. The first time, it explains what is shared and
 * turns sharing on only when the user presses "Share"; "Not now", Back or a dismissal leave it off and the
 * explanation is shown again next time. Once the user has pressed "Share", later requests turn sharing on directly.
 */
@MainThread
public final class TrafficSharingDialog
{
  public interface Listener
  {
    /**
     * Called once the request is settled, with the saved choice.
     */
    void onSharingResult(boolean enabled);
  }

  private TrafficSharingDialog() {}

  /**
   * Call it only when the user turns the switch on.
   *
   * @return the dialog shown, which its owner dismisses when its screen goes away, or null when none was needed.
   */
  @Nullable
  public static AlertDialog requestEnable(@NonNull Context context, @NonNull Listener listener)
  {
    if (Config.isTrafficSharingExplained())
    {
      TrafficManager.INSTANCE.setSharingEnabled(true);
      listener.onSharingResult(TrafficManager.INSTANCE.isSharingEnabled());
      return null;
    }

    return new MaterialAlertDialogBuilder(context, R.style.MwmTheme_AlertDialog)
        .setTitle(R.string.traffic_sharing_dialog_title)
        .setView(LayoutInflater.from(context).inflate(R.layout.dialog_traffic_sharing, null))
        .setPositiveButton(R.string.traffic_sharing_share,
                           (dialog, which) -> {
                             Config.setTrafficSharingExplained();
                             TrafficManager.INSTANCE.setSharingEnabled(true);
                           })
        .setNegativeButton(R.string.traffic_sharing_not_now, null)
        // Runs after a button's handler, and on Back or a tap outside as well.
        .setOnDismissListener(dialog -> listener.onSharingResult(TrafficManager.INSTANCE.isSharingEnabled()))
        .show();
  }
}
