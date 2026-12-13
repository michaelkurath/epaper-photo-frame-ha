# Add a second frame without changing the 7.3-inch setup

This companion is for the **13.3-inch Spectra 6 P133_SP6 + EE02** profile, not
the 7.3-inch P073_SP6/EE04. Portrait geometry is 1200 × 1600; landscape is
1600 × 1200. Both send 960,000 bytes per RAW frame. Each app has its own
private data directory, so its albums, schedule and queue are independent.

## Install when the second frame is ready

1. Reload the Home Assistant app store and install **ePaper Photo Frame 13.3**
   from the same repository as the original app. Leave the original app,
   token, and controller address alone.
2. In the new app's configuration, set a **new** randomly generated device
   API token (at least 16 characters; use a password manager). Do not reuse
   the original token or use a Home Assistant access token. Set the desired
   orientation. The EE02 display profile is fixed.
3. Leave the new app's device port at **8081** if free. If another app uses it,
   choose a different unused host port in the new app's Network configuration.
   Do not change 8080 on the original app. Do not forward either port out of
   the LAN. The app dashboard is accessed through Home Assistant, not that
   device port.
4. Start the new app and open **ePaper Frame 13.3** in the sidebar. Under
   **Alben**, add the Google Photos share link(s) you want. Use the same album
   link in both apps if desired; this still leaves both queues independent.
5. In the **EE02** controller sketch's local `secrets.h`, set the app URL to
   `http://<PI-LAN-IP>:8081` (or your chosen port) and use the **new** token.
   Do not reflash the working EE04, reuse its firmware, or copy its secrets.
   Follow the [EE02 hardware and firmware notes](https://github.com/michaelkurath/epaper-photo-frame-ha/tree/main/firmware/ee02_photo_frame)
   for the panel wiring and first USB-powered test.

## First bench check

- Before switching to a battery, send a distinctive image to the 13.3-inch
  queue. Verify the physical panel refresh, expected orientation, the 960,000
  byte frame transfer, and a successful report in the second dashboard.
- Queue two different images, one in each dashboard. Give just the 13.3-inch
  frame a refresh opportunity; the 7.3-inch image and manual queue must be
  unchanged. Repeat in the other direction, or observe independent scheduled
  refreshes. Do not assume a retained ePaper image proves a device is powered.
- If anything fails, stop the **13.3-inch app**. No need to stop, uninstall,
  reset or reconfigure the original app.

## Maintenance

The Docker build uses the app code from an exact upstream repository commit
(the merged 0.6.9 baseline), not from the moving main branch. The pin and
version should be updated together when intentionally upgrading the companion.
CI starts both variants and tests their separate device ports, tokens, output
sizes and photo acknowledgements. That is not a physical display or Pi test.
