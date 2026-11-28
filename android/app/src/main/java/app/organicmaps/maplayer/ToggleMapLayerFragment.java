package app.organicmaps.maplayer;

import android.content.Context;
import android.os.Bundle;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.widget.SwitchCompat;
import androidx.fragment.app.Fragment;
import androidx.recyclerview.widget.LinearLayoutManager;
import androidx.recyclerview.widget.RecyclerView;
import app.organicmaps.BuildConfig;
import app.organicmaps.MwmApplication;
import app.organicmaps.R;
import app.organicmaps.maplayer.traffic.TrafficSharingDialog;
import app.organicmaps.sdk.maplayer.Mode;
import app.organicmaps.sdk.maplayer.traffic.TrafficManager;
import app.organicmaps.sdk.util.SharedPropertiesUtils;
import app.organicmaps.util.ThemeSwitcher;
import app.organicmaps.util.Utils;
import app.organicmaps.util.bottomsheet.MenuBottomSheetFragment;
import app.organicmaps.widget.recycler.SpanningLinearLayoutManager;
import com.google.android.material.button.MaterialButton;
import java.util.ArrayList;
import java.util.List;

public class ToggleMapLayerFragment extends Fragment
{
  private static final String LAYERS_MENU_ID = "LAYERS_MENU_BOTTOM_SHEET";
  @Nullable
  private LayersAdapter mAdapter;
  private MapButtonsController mMapButtonsController;
  @Nullable
  private View mSharingRow;
  @Nullable
  private SwitchCompat mSharingSwitch;
  @Nullable
  private AlertDialog mSharingDialog;
  @NonNull
  private final TrafficManager.SharingListener mSharingListener = enabled -> refreshSharing();

  @Nullable
  @Override
  public View onCreateView(@NonNull LayoutInflater inflater, @Nullable ViewGroup container,
                           @Nullable Bundle savedInstanceState)
  {
    View mRoot = inflater.inflate(R.layout.fragment_toggle_map_layer, container, false);

    mMapButtonsController =
        (MapButtonsController) requireActivity().getSupportFragmentManager().findFragmentById(R.id.map_buttons);
    MaterialButton mCloseButton = mRoot.findViewById(R.id.close_button);
    mCloseButton.setOnClickListener(view -> closeLayerBottomSheet());

    initRecycler(mRoot);
    initSharing(mRoot);
    return mRoot;
  }

  @Override
  public void onDestroyView()
  {
    if (BuildConfig.TRAFFIC_CROWD_REPORTS)
      TrafficManager.INSTANCE.removeSharingListener(mSharingListener);
    if (mSharingDialog != null)
    {
      final AlertDialog dialog = mSharingDialog;
      mSharingDialog = null;
      dialog.dismiss();
    }
    mSharingRow = null;
    mSharingSwitch = null;
    super.onDestroyView();
  }

  private void initSharing(@NonNull View root)
  {
    if (!BuildConfig.TRAFFIC_CROWD_REPORTS)
      return;

    mSharingRow = root.findViewById(R.id.traffic_sharing);
    mSharingSwitch = root.findViewById(R.id.traffic_sharing_switch);
    mSharingRow.setVisibility(View.VISIBLE);
    mSharingRow.setOnClickListener(v -> mSharingSwitch.toggle());
    TrafficManager.INSTANCE.addSharingListener(mSharingListener);
    refreshSharing();
  }

  // Off and disabled, with its summary, while traffic is off. Toggling the traffic layer notifies the listener.
  private void refreshSharing()
  {
    if (mSharingRow == null || mSharingSwitch == null)
      return;

    final boolean trafficEnabled = TrafficManager.INSTANCE.isEnabled();
    mSharingRow.setEnabled(trafficEnabled);
    mSharingRow.findViewById(R.id.traffic_sharing_title).setEnabled(trafficEnabled);
    mSharingRow.findViewById(R.id.traffic_sharing_summary).setEnabled(trafficEnabled);
    mSharingSwitch.setEnabled(trafficEnabled);
    mSharingSwitch.setOnCheckedChangeListener(null);
    // While the explanation is open, the switch stays where the user put it.
    if (mSharingDialog == null)
      mSharingSwitch.setChecked(TrafficManager.INSTANCE.isSharingEnabled());
    mSharingSwitch.setOnCheckedChangeListener((button, isChecked) -> onSharingSwitched(isChecked));
  }

  private void onSharingSwitched(boolean isChecked)
  {
    if (!isChecked)
    {
      TrafficManager.INSTANCE.setSharingEnabled(false);
      return;
    }
    mSharingDialog = TrafficSharingDialog.requestEnable(requireContext(), enabled -> {
      mSharingDialog = null;
      refreshSharing();
    });
  }

  private void initRecycler(@NonNull View root)
  {
    RecyclerView recycler = root.findViewById(R.id.recycler);
    RecyclerView.LayoutManager layoutManager =
        new SpanningLinearLayoutManager(requireContext(), LinearLayoutManager.HORIZONTAL, false);
    recycler.setLayoutManager(layoutManager);
    mAdapter = new LayersAdapter(getLayersItems());
    recycler.setAdapter(mAdapter);
    recycler.setNestedScrollingEnabled(false);
  }

  private List<LayerBottomSheetItem> getLayersItems()
  {
    List<Mode> availableLayers = LayersUtils.getAvailableLayers();
    List<LayerBottomSheetItem> items = new ArrayList<>();
    for (Mode layer : availableLayers)
    {
      items.add(LayerBottomSheetItem.create(requireContext(), layer, this::onItemClick));
    }
    return items;
  }

  private void onItemClick(@NonNull View v, @NonNull LayerBottomSheetItem item)
  {
    Mode mode = item.getMode();
    Context context = v.getContext();
    SharedPropertiesUtils.setLayerMarkerShownForLayerMode(mode);
    mode.setEnabled(context, !mode.isEnabled(context));
    // TODO: dirty hack :(
    if (mode == Mode.OUTDOORS)
      ThemeSwitcher.INSTANCE.synchronizeMapStyle(v.getContext(), true);
    mAdapter.notifyDataSetChanged();
    mMapButtonsController.updateLayerButton();
    if (MwmApplication.from(context).getIsolinesManager().shouldShowNotification())
      Utils.showSnackbar(context, v.getRootView(), R.string.isolines_toast_zooms_1_10);
  }

  private void closeLayerBottomSheet()
  {
    MenuBottomSheetFragment bottomSheet =
        (MenuBottomSheetFragment) requireActivity().getSupportFragmentManager().findFragmentByTag(LAYERS_MENU_ID);
    if (bottomSheet != null)
      bottomSheet.dismiss();
  }
}
