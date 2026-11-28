package app.organicmaps.sdk.maplayer.traffic;

import androidx.annotation.MainThread;
import androidx.annotation.NonNull;
import app.organicmaps.sdk.util.log.Logger;
import java.util.ArrayList;
import java.util.List;

@SuppressWarnings("unused")
@MainThread
public enum TrafficManager {
  INSTANCE;

  private static final String TAG = TrafficManager.class.getSimpleName();

  @NonNull
  private final TrafficState.StateChangeListener mStateChangeListener = new TrafficStateListener();

  @NonNull
  private TrafficState mState = TrafficState.DISABLED;

  @NonNull
  private final List<TrafficCallback> mCallbacks = new ArrayList<>();

  @NonNull
  private final List<SharingListener> mSharingListeners = new ArrayList<>();

  private boolean mInitialized = false;

  public void initialize()
  {
    Logger.d(TAG, "Initialization of traffic manager and setting the listener for traffic state changes");
    TrafficState.nativeSetListener(mStateChangeListener);
    mInitialized = true;
  }

  public void toggle()
  {
    checkInitialization();

    if (isEnabled())
      disable();
    else
      enable();
  }

  private void enable()
  {
    Logger.d(TAG, "Enable traffic");
    TrafficState.nativeEnable();
    notifySharingChanged();
  }

  private void disable()
  {
    checkInitialization();

    Logger.d(TAG, "Disable traffic");
    // The core turns the sharing of speeds off together with traffic.
    TrafficState.nativeDisable();
    notifySharingChanged();
  }

  public boolean isEnabled()
  {
    checkInitialization();
    return TrafficState.nativeIsEnabled();
  }

  /**
   * The saved choice to share anonymous speeds during car navigation. Off by default, always off while traffic is
   * off, and always off in a build without crowd reports.
   */
  public boolean isSharingEnabled()
  {
    checkInitialization();
    return TrafficState.nativeIsSharingEnabled();
  }

  /**
   * Saves and applies the choice to share anonymous speeds. Call it with true only on the user's explicit action.
   * It stays off while traffic is off.
   */
  public void setSharingEnabled(boolean enabled)
  {
    checkInitialization();

    Logger.d(TAG, "Set sharing of speeds enabled = " + enabled);
    TrafficState.nativeSetSharingEnabled(enabled);
    notifySharingChanged();
  }

  public void addSharingListener(@NonNull SharingListener listener)
  {
    if (!mSharingListeners.contains(listener))
      mSharingListeners.add(listener);
  }

  public void removeSharingListener(@NonNull SharingListener listener)
  {
    mSharingListeners.remove(listener);
  }

  private void notifySharingChanged()
  {
    final boolean enabled = TrafficState.nativeIsSharingEnabled();
    // A copy: a listener may remove itself.
    for (SharingListener listener : new ArrayList<>(mSharingListeners))
      listener.onSharingChanged(enabled);
  }

  public void attach(@NonNull TrafficCallback callback)
  {
    checkInitialization();

    if (mCallbacks.contains(callback))
    {
      throw new IllegalStateException("A callback '" + callback
                                      + "' is already attached. Check that the 'detachAll' method was called.");
    }
    Logger.d(TAG, "Attach callback '" + callback + "'");
    mCallbacks.add(callback);
    postPendingState();
  }

  private void postPendingState()
  {
    mStateChangeListener.onTrafficStateChanged(mState.ordinal());
  }

  public void detachAll()
  {
    checkInitialization();

    if (mCallbacks.isEmpty())
    {
      Logger.w(TAG,
               "There are no attached callbacks. Invoke the 'detachAll' method "
                   + "only when it's really needed!",
               new Throwable());
      return;
    }

    for (TrafficCallback callback : mCallbacks)
      Logger.d(TAG, "Detach callback '" + callback + "'");
    mCallbacks.clear();
  }

  private void checkInitialization()
  {
    if (!mInitialized)
      throw new AssertionError("Traffic manager is not initialized!");
  }

  public void setEnabled(boolean enabled)
  {
    checkInitialization();

    if (isEnabled() == enabled)
      return;

    if (enabled)
      enable();
    else
      disable();
  }

  private class TrafficStateListener implements TrafficState.StateChangeListener
  {
    @Override
    @MainThread
    public void onTrafficStateChanged(int index)
    {
      TrafficState newTrafficState = TrafficState.values()[index];
      Logger.d(TAG, "onTrafficStateChanged current state = " + mState + " new value = " + newTrafficState);

      if (mState == newTrafficState)
        return;

      mState = newTrafficState;
      mState.activate(mCallbacks);
    }
  }

  public interface SharingListener
  {
    void onSharingChanged(boolean enabled);
  }

  public interface TrafficCallback
  {
    void onEnabled();
    void onDisabled();
    void onWaitingData();
    void onOutdated();
    void onNetworkError();
    void onNoData();
    void onExpiredData();
    void onExpiredApp();
  }
}
