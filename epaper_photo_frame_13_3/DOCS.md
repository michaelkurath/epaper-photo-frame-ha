# Add a second frame without changing the 7.3-inch setup

This companion is for the **13.3-inch Spectra 6 P133_SP6 + EE02** profile, not
the 7.3-inch P073_SP6/EE04. Portrait geometry is 1200 × 1600; landscape is
1600 × 1200. Both send 960,000 bytes per RAW frame. Each app has its own
private data directory, so its albums, schedule and queue are independent.

## Install when the second frame is ready

1. Reload the Home Assistant app store and install **Forma Dashboard 13.3**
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
4. Start the new app and open **Forma Dashboard 13.3** in the sidebar. Under
   **Cloud-Alben**, add Google Photos or public iCloud album links. Using the
   same album in both apps does not combine their queues. Under **Lokal** you
   can upload photos, set a storage limit and create a QR invitation.
   For the companion use `http://homeassistant.local:8081` or the Pi's private
   IP with the companion's actual host port. Each app generates its own QR link.
   Do not forward either port through the router.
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
(the 0.6.21 app baseline for this release), not from the moving main branch.
Keep this immutable pin and the companion version in sync when upgrading.
When the pin targets an earlier commit in the same PR, use a normal merge
that preserves the pinned commit in the default branch's history, not a squash.
CI starts both variants and checks separate device ports, tokens, queues, output
sizes, local photo storage and family upload permissions. That is not a physical display or Pi test.

### Experimental Smart Focus

Set `smart_focus_engine` to `onnx` in this app configuration and restart
only this app. The default `legacy` is unchanged. See the primary app documentation
for model behavior, the fallback and pilot licensing notes.
