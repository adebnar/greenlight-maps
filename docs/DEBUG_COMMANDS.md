# Available debug commands

Organic Maps exposes debug commands to help you control the native components (engine, editor, navigation, ...). **These commands are not intended for regular users** and are only used for debug purposes. Please only use these commands if you are working on Organic Maps.

Each command is entered in the search input (Android and iOS) and are activated as soon as the full search keyword is entered. Unless specified, the effects triggered are discarded after a restart.

For more information, please see the source code at [`Framework::ParseSearchQueryCommand`](../map/framework.cpp).

## Drape

### Themes

- `?dark` or `mapstyle:dark`: Enable night mode for the map view only. You may need to change the zoom level to reload the view.
- `?light` or `mapstyle:light`: Enable light mode for the map view only. You may need to change the zoom level to reload the view.
- `?odark` or `mapstyle:outdoors_dark`: Same as `?dark`, but using the outdoor variant.
- `?olight` or `mapstyle:outdoors_light`: Same as `?light`, but using the outdoor variant.
- `?vdark` or `mapstyle:vdark`: Same as `?dark`, but using the vehicle variant.
- `?vlight` or `mapstyle:vlight`: Same as `?light`, but using the vehicle variant.

### Post processing

- `?aa` or `effect:antialiasing`: Enable antialiasing.
- `?no-aa` or `effect:no-antialiasing`: Disable antialiasing.

### Map layers

- `?scheme`: Enable the subway layer.
- `?no-scheme`: Disable the subway layer.
- `?isolines`: Enable the isolines layer.
- `?no-isolines`: Disable the isolines layer.
- `?terrain-blocks`: Highlight the downloaded terrain blocks on the world zooms (z1-7), off by default and not saved.
- `?no-terrain-blocks`: Disable the terrain blocks highlight.

### 3D mode (for the Qt desktop app only)
- `?3d`: Enable 3D (perspective) mode.
- `?b3d`: Enable 3D buildings.
- `?2d`: Disable 3D mode and buildings.

The source code is at [`SearchPanel::Try3dModeCmd`](../qt/search_panel.cpp).

### Information

- `?debug-info`: Show renderer version, zoom scale and FPS counter in the top left corner of the map.
- `?debug-info-always`: Same as `?debug-info`, but persists across restarts.
- `?no-debug-info`: Disables the debug info.
- `?debug-rect`: Shows boxes around icons and labels. When the icon/label is shown, the box is green. When the icon/label cannot be shown, the box is red with a blue arrow indicating which icon/label prevents rendering. When the icon/label is not ready for display, the box is yellow (check the `Update` method of [`dp::OverlayHandle`](../drape/overlay_handle.hpp) and derived classes for more information).
- `?no-debug-rect`: Disables the debug boxes.

### Drape rendering engine

All the following commands require an app restart:

- `?gl`: Forces the OpenGL renderer. OpenGL renderer is supported on all platforms and is used by default on older Android devices and on the desktop.
- `?vulkan`: Forces the Vulkan renderer on Android. Vulkan is used by default on newer Android 7+ devices.
- `?metal`: Forces the Metal renderer. It is used by default on iOS and can be ported/enabled with some effort on Mac OS X too.

## Editor

- `?edits`: Shows the list of map edits (local and uploaded) made with the app in the search results. Useful to debug what was not uploaded yet.
- `?eclear`: Clears the locally stored list of edits. Warning: all local changes that are not yet uploaded to OpenStreetMap.org will be lost! Everything that was already uploaded to OSM stays there untouched.

## Routing

- `?debug-cam`: Force-enables speed cameras in all countries.
- `?no-debug-cam`: Reverts speed camera setting to default.

## Downloader

- `?map-download-server`: Shows the currently configured map download server, or `default`.
- `?map-download-server:https://example.com/`: Downloads maps from the specified HTTP(S) server instead of the server list from the metaserver/default configuration. The server must provide the same version of mwm map files as in data/countries.txt, and mush use the same path layout as the official CDN, for example `maps/<version>/<file>.mwm` under the configured base URL. This setting persists across restarts.
- `?no-map-download-server`: Removes the custom map download server and falls back to the default server selection logic. Changing this setting is rejected while map downloads are active.

## Traffic

- `?traffic-layer`: Enable the traffic layer and traffic-aware car routing. This setting persists across restarts.
- `?no-traffic-layer`: Disable the traffic layer. No traffic data is requested while it is disabled.
- `?traffic-server`: Shows the currently configured traffic data server, or `none`.
- `?traffic-server:https://example.com/`: Downloads traffic data from the specified server. The server must use the layout `<version>/<Region>.traffic` under the configured base URL, see [TRAFFIC.md](TRAFFIC.md). The URL must be `https://`, or `http://` to `127.0.0.1`, `localhost` or `10.0.2.2` (the computer that runs the Android emulator), for a test server. This setting persists across restarts.
- `?no-traffic-server`: Removes the custom traffic data server.

`?traffic-layer` and `?traffic-server:` are commands in debug builds only: a search query can come from a link (`om://search?query=…`, run at once without a tap), and in a release build a link must not choose where the traffic requests go. A release build also ignores a traffic or report server saved earlier (by a debug build or an older version) and uses `TRAFFIC_DATA_BASE_URL` and `TRAFFIC_REPORT_BASE_URL`, which must then be `https://` or empty (a release build with another URL there does not compile). `?no-traffic-layer`, `?traffic-server` and `?no-traffic-server` work in every build; in a release build the layer is turned on in the app.
- `?traffic-sharing`: Turns on the sharing of anonymous speeds during car navigation, as the switch in the app does. It stays off while the traffic layer is off. This setting persists across restarts.
- `?no-traffic-sharing`: Turns the sharing of anonymous speeds off; reports not sent yet are dropped.
- `?traffic-report-server:https://example.com/`: Sends crowd reports to `<URL>/report` instead of `TRAFFIC_REPORT_BASE_URL` (empty by default, and with no URL nothing is observed). The URL follows the rules of `?traffic-server:`: `https://`, or `http://` to `127.0.0.1`, `localhost` or `10.0.2.2`. This setting persists across restarts.
- `?no-traffic-report-server`: Removes the custom report server and shows the one left, or `none`.

These four commands exist only in builds with `TRAFFIC_CROWD_REPORTS` (CMake option, Gradle property `app.organicmaps.trafficCrowdReports`). `?traffic-sharing` and `?traffic-report-server:` are commands in debug builds only: a search query can come from a link (`om://search?query=…`), and in a release build a link must not turn sharing on without the consent dialog or choose where reports go. `?no-traffic-sharing` and `?no-traffic-report-server` work in every build.

## GPS

- `?gpstrackaccuracy:XXX`: Changes the accuracy of the GPS while recording tracks. Replace `XXX` by the desired horizontal accuracy. Works only on iOS for now.

## Place Page

- `?all-types`: Shows all internal types in place page
- `?no-all-types`: Disables showing all internal types in place page
