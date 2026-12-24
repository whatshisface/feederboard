# Full-screen flight board

After [installation](../README.md#try-the-demo), run `.venv/bin/feederboard-screen`
from the checkout. Open [127.0.0.1:8081](http://127.0.0.1:8081/) on the same
computer. Change `screen_port` if needed. The separate LED control panel uses
port 8080.

## Navigate

| Action | Gesture |
| --- | --- |
| Show details | Tap a flight row or map icon. On a focused row, press Enter or Space. |
| Close details | Tap ×, the panel background or empty space, or press Escape. |
| Change list pages | Swipe left or right with one finger. |
| Switch between map and list | Swipe horizontally with two fingers together. |
| Move or zoom the map | Drag empty space with one finger. Pinch or spread two fingers. |
| Open configuration | Tap the top center, then tap the menu icon that appears. |

A touch pauses automatic paging and rotation for 60 seconds. Flight data keeps
updating. The selected flight follows you across views until you close it or
its position expires. Each map visit resets manual pan and zoom.

## Adjust the display

**Save and apply** updates the local YAML and restarts tracking. **Reload**
restores saved values. Close with × to discard unsaved changes.

- Use `scene: auto` to alternate map and list, or choose `map` or `list`.
  A zero duration skips that view. The screen has no single-flight scene.
- Change `screen_page_seconds` for list paging (default 12). The number of
  visible rows adapts to the screen.
- Set `map_radius_miles` and `map_zoom_levels` for the map cycle. A radius
  of 200 and zoom of 2 show 100 statute miles horizontally from the center.
- Adjust `screen_map_brightness` for the basemap and `map_details` for trails
  and fading. New map areas need internet. Previously viewed tiles are cached
  locally. See [tile settings](../feederboard.example.yaml) for source and credit.
- Tapping a flight can trigger an FR24 lookup even when automatic lookups
  are off. Check [provider settings](SETUP.md#optional-route-lookups) before adding keys.

## GPS and Wi-Fi

Under **Configuration → Location**, select **Manual** or **GPS when available**.
GPS uses local gpsd and falls back to your saved coordinates when a fresh fix
is unavailable. See [GPS and Ultrafeeder](DEVELOPMENT.md#gps-and-ultrafeeder)
to share the position with a decoder.

Under **Configuration → Wi-Fi**, choose **Scan networks**, select an open or
WPA-Personal network, enter the password if prompted and tap **Connect**.
NetworkManager remembers the connection. See [Wi-Fi setup](DEVELOPMENT.md#wi-fi-setup)
for Raspberry Pi OS permissions.

For unattended use, follow [start on boot](SETUP.md#start-on-boot) and
[Chromium kiosk setup](SETUP.md#chromium-kiosk).
