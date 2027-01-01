# Forma Dashboard

## Installation from the public GitHub repository

1. In Home Assistant open **Settings → Apps → App store**.
2. Open the repository management menu and add
   `https://github.com/michaelkurath/epaper-photo-frame-ha`.
3. Refresh the App store if necessary, select **Forma Dashboard**, and
   install it.
4. Configure the required options below, save them, and start the App.

For local development, the complete `epaper_photo_frame` directory can instead
be copied to Samba's `local_apps` share. The resulting path must be
`local_apps\\epaper_photo_frame\\config.yaml`; avoid an accidental second
nested `epaper_photo_frame` folder. The included `scripts/deploy-local.sh` can
perform this copy when `local_apps` is mounted as a normal directory.

Existing installations called **ePaper Photo Frame** update in place:
**Forma Dashboard** uses the same add-on ID, configuration, ports and data.
Do not uninstall the old version to change the name.

## Required options

- `album_url` (optional): existing installs can keep using their first
  share link. Both Google Photos and public iCloud Shared Album links work here. A first link saved under **Cloud-Alben** takes precedence.
  New installs can leave this blank and set both links in the dashboard.
- `api_token`: a random secret with at least 16 characters. The same token will
  later be entered in the ESP32 firmware configuration.

The link and token live in `/data/options.json` inside the App data volume and
are intentionally absent from Git.

## Display profile

Choose the profile that exactly matches the physical panel and controller:

| App value | Panel | Controller | Portrait | Landscape | RAW bytes |
| --- | --- | --- | ---: | ---: | ---: |
| `spectra_7_3_ee04` | 7.3-inch Spectra 6 (P073_SP6) | XIAO EE04 | 480 x 800 | 800 x 480 | 192,000 |
| `spectra_13_3_ee02` | 13.3-inch Spectra 6 (P133_SP6) | XIAO EE02 | 1200 x 1600 | 1600 x 1200 | 960,000 |

The 7.3-inch 50-pin panel is not electrically interchangeable with the EE02
board used by the 13.3-inch panel. Change `display_model` in the App
configuration, save, and restart the App. Existing installations default to
`spectra_13_3_ee02` for backwards compatibility.

One App instance serves one active display profile at a time. Switching between
the prototype and final panel is supported; serving both resolutions to two
controllers simultaneously would require per-device profiles and is not part of
this release.

## First test

1. Start the App and open its Web UI.
2. Press **Album jetzt synchronisieren**.
3. Confirm that the photo count is non-zero and a six-colour preview appears.
4. From the local network, check `http://HOME_ASSISTANT_IP:8080/health`.

## Device API

All `/api/device/*` calls require this header:

```text
Authorization: Bearer YOUR_API_TOKEN
```

Endpoints:

- `GET /api/device/config`: protocol version, display geometry, palette, exact
  RAW size, sleep interval, and night pause.
- `GET /api/device/current.png` / `current.raw`: current frame, or the planned
  frame on first boot or when a manual override is pending.
- `POST /api/device/next.png` / `next.raw`: return the planned next frame,
  as PNG or packed 4-bit palette indices respectively. Repeat requests keep
  that selection until a physical controller confirms display.
- `POST /api/device/report`: record controller state, displayed frame, battery,
  Wi-Fi signal, and cycle duration. Updated EE04 controllers can attach optional
  integer `battery_mv` (2500–4350) to the existing wake report.

RAW data contains two pixels per byte: the first pixel in the high nibble and
the second in the low nibble. Palette indices are `0 white`, `1 black`, `2 red`,
`3 yellow`, `4 blue`, `5 green`. The final mapping to the selected controller
driver remains a firmware concern so it can be changed without touching the
album or rendering modules. The configuration response also includes
`display_model`; firmware rejects a profile intended for the other physical
panel.

## Dashboard tabs

- **Vorschau** opens first. Browse and crop the preview photo, or choose it for
  the next refresh.
- **Fotos** is the full library, including favourites.
- **Warteschlange** shows what is on the physical frame and what comes next,
  plus the editable order.
- **Lokal** is for stored photos, storage limits and the family QR upload.
- **Cloud-Alben** accepts one share link per album without a provider selector. Either
  slot accepts Google Photos or a public iCloud Shared Album
  (`photos.icloud.com/shared/album/…` or `icloud.com/sharedalbum/#…`, without signing in). The
  sources may be mixed. Private invitations and temporary iCloud Links are not
  supported. Existing links are retained and are never displayed by the UI or
  returned by the status API. Both albums feed one rotation; identical IDs from
  the same provider appear once. **Jetzt synchronisieren** checks both albums.
  If one fails, its last readable photos remain and the other album can update.
  A replacement is saved only once it loads successfully. Either slot can be
  cleared with **Link entfernen**. Forma removes that source from its rotation
  and queue; shared photos from the other slot and local photos are unchanged.
  If the first link came from the add-on configuration, Forma stops using it
  even after restart; clear the optional `album_url` setting separately if you
  also want to erase its value from the Home Assistant add-on configuration.
  Nothing is deleted from the original cloud albums. No firmware update is needed.
- **Einstellungen** contains the display profile, photo adjustments and
  schedule. Under **Bildoptionen**, the **Intelligenter Ausschnitt** can fill
  the free area with **Weiss** (default) or **Automatisch aus dem Foto**. Auto
  chooses one solid Spectra 6 colour from the photo edges bordering the free
  area; it falls back to white when there is no clear match. It does not change
  the crop. Select **Anzeige übernehmen**, then **Zur Fotovorschau** to see
  the same render used for the physical frame on its next refresh.
- **Diagnose** shows the physical frame status. Expand **Display-Controller-Simulator**
  to run tests. Closing it or leaving the tab stops automatic cycles after any
  in-flight cycle finishes.

## Private family photo uploads

**Lokaler Speicher** keeps uploaded photos on this Home Assistant host, separate
from the iCloud and Google Photos albums. The photo library, queue and display
can use all three sources. With no cloud link configured, local photos work on
their own. ESP32 firmware is unchanged.

1. Open Forma inside Home Assistant. In **Lokaler Speicher**, choose your
   storage limit (default 256 MiB) or upload photos there as the administrator.
2. For family uploads, enter the frame's LAN base address, for example
   `http://homeassistant.local:8080` or your Home Assistant private IPv4 address
   and the configured controller port. Generate the QR code. On the home Wi-Fi,
   scan it, select a photo, then tap upload. No Home Assistant login is needed
   for this narrow upload-only page.
3. Keep the QR code in the family. Anyone who has it and can reach the local
   upload endpoint can add a photo, but cannot list, read, remove or manage
   photos or change Home Assistant settings. Rotating the invitation invalidates
   the old QR code. Revoking it stops family uploads until you invite again.
4. The **Lokaler Speicher** section shows usage and lets the administrator
   remove local photos. Deletion removes them from the rotation and queue
   without touching iCloud or Google Photos. A physical ePaper image does not
   vanish immediately: it remains until the frame displays another image.

Use this only on a trusted local network. Do not forward the controller port
from your router, put it behind a public proxy, or post the QR code publicly.
No external service sees the QR payload. With plain HTTP, the invite secret
and photos are not encrypted on the local network. Turn off the invite when
not needed. Standard Home Assistant backups may include the local photo data.

## Schedule on the dashboard

Under **Einstellungen**, **Zeitplan** sets the photo update interval
(1–168 hours) and the start and end of the night pause. Equal start/end times
disable the pause. The frame gets these settings the next time it wakes and
fetches its configuration; saving can't wake a sleeping frame.

Saved dashboard values override just these three app options and survive app
restarts. Choose **App-Konfiguration verwenden** to remove the dashboard
override and return to the app's configuration. Other app settings, including
the album, device token and display profile, are not changed.

## Physical frame status

**Fotorahmen** shows the last report and contact, the last confirmed display
refresh, and any error reported since that refresh. Browser-simulator reports
are excluded. A scheduled-sleep report can show an estimated next wake; the app
marks the estimate as overdue after 15 minutes without newer telemetry. It
does not claim that the frame is offline. Night-pause reports do not provide
a wake estimate. For existing devices, a refresh time becomes known once the
frame sends a successful display report.

EE04 with voltage telemetry enabled shows **Letzte Akkuspannung** and when
Home Assistant received the last usable measurement. Reports without a
measurement do not erase it or change its timestamp. This is approximate
voltage at the BAT input, not percentage, charging status, or a battery
presence check; USB power can affect it. Older firmware still works and
shows **Noch kein Messwert**.

EE04 firmware 0.2.4-ha also supports a local **CHARGE SOON** badge. Its
threshold is set on the frame after measuring the actual battery and is off by
default. It is drawn into normal physical photo refreshes only, not the app's
preview; it does not require a server update.

## Automatic slideshow and manual override

**Warteschlange → Bildwechsel** shows **Aktuell auf dem Rahmen** (the photo last confirmed by
the physical frame) and **Als Nächstes** (the planned next photo). On an existing
installation, the current image can remain unknown until the next confirmed
refresh. Browsing **Vorschau** does not change either photo on the frame.

**Automatisch** selects a photo for the scheduled rotation and holds that
selection through app restarts and retries until a physical refresh is
confirmed. Under **Fotos**, browse all synced photos, mark favourites, or
add multiple photos to the queue. Drag rows to change their order or use
the move buttons. **Dieses Foto als Nächstes anzeigen** places the
previewed photo at the front without losing the rest of the queue.

Only a confirmed display on the physical frame consumes the queued photo.
Automatic rotation resumes when the queue is empty. **Zurück zu Automatisch**
clears the queue; a download already in progress cannot be recalled. An
album sync removes inactive photos from the queue. Preview and simulation
do not advance it, wake the frame early, or bypass the night pause.

RESET normally redraws the current photo; it shows a pending manual override
instead when outside the night pause. The dashboard features do not require
a firmware update. EE04 firmware 0.2.3-ha additionally makes the physical
**KEY1** button request the queued or next automatic photo. KEY1 respects
the night pause and works from timer deep sleep or the USB bench mode.

## Controller simulator

Expand **Display-Controller-Simulator** under **Diagnose**. Closing it or leaving this tab stops automatic
cycles after any in-flight cycle finishes. The browser simulator follows the
planned ESP32 cycle instead of merely previewing a PNG:

1. wake and fetch `/api/device/config`;
2. skip the display refresh during the configured night window;
3. download the packed RAW frame and validate dimensions, byte count, and all
   palette indices;
4. reconstruct the display image directly from the RAW data;
5. report the displayed frame and simulated device telemetry;
6. enter simulated deep sleep until the next cycle.

Automatic mode advances a virtual clock by the real frame interval while only
waiting 5, 10, or 30 seconds in the browser. It therefore tests multi-cycle and
night-window behaviour without waiting several hours.

## Controller firmware

The repository contains panel-specific implementations under
`firmware/ee02_photo_frame` and `firmware/ee04_photo_frame`. They target the
13.3-inch/EE02 and 7.3-inch/EE04 combinations respectively, both with a XIAO
ESP32-S3 Plus.

The controller uses the same API as the simulator. It validates protocol
version, dimensions, palette, frame headers, RAW length, and every packed
palette index before calling the physical display update. It automatically
selects portrait or landscape rotation from the dimensions supplied by the
App. Server time and the configured night window control timer deep sleep.

The first USB test should be performed with deep sleep disabled. Each firmware
folder documents its Arduino preparation, wiring precautions, secrets file and
commissioning steps.

## Operational behaviour

- Album metadata refreshes at startup and then at the configured interval.
- New automatic selections prefer unseen photos before already-used photos.
- Afterwards selection is random, excluding the immediately previous image.
- Originals and rendered files are cached in the persistent App data volume.
- A failed album refresh preserves the cache and the last rendered frame.
- The controller, not Home Assistant, owns deep sleep. The App exposes the
  configured frame and night intervals through `/api/device/config`.
- **Füllen (Beschnitt)** is full bleed and follows the detected faces or your
  manual focus. If the faces don't all fit, it favours the largest; a tight crop
  can still cut off parts of the photo. **Intelligenter Ausschnitt** will zoom
  out to keep detected faces. At the default 15% unused area it aims for at
  least 85% coverage, but can leave a wider border to protect faces or avoid a
  severely cropped photo without reliable detection. **Ganzes Bild** never
  crops. In either cropping mode, open **Ausschnitt wählen** in **Vorschau**.
  Drag the yellow frame over the uncropped photo with a finger or mouse (or
  use arrow keys) and use **Rahmengrösse** to zoom. **Ausschnitt speichern**
  saves the exact frameless crop for this photo, overriding the automatic
  framing. **Zurück zu Automatik** removes the override. Saving updates the
  preview and the next normal render of this photo; it doesn't wake the frame
  or move this photo to the front of the queue. The full-photo thumbnail is
  only available via the Home Assistant dashboard, without EXIF metadata.
- **Randfarbe** applies to all fit modes whenever the image leaves padding,
  including manual crops beyond the original. White is a solid white ink.
  Automatic selects one of the six panel inks from the unenhanced visible
  photo edges, falling back to white if the edges disagree. Padding is never
  dithered; a full-bleed photo remains unchanged. The device receives the
  same ink indices as the preview on its next refresh.
- Dithering strength is configurable from 0–100%. A value of 0% produces calm,
  hard colour areas; 100% uses full Floyd-Steinberg error diffusion. The 50%
  default first moves colours closer to the Spectra 6 palette and then applies
  error diffusion, which usually gives photos and faces a less grainy result.

## Privacy and limitations

Anyone with a public album link can view that album. Use a dedicated album with
photos you are happy to share by link, and only paste links into the private
Home Assistant dashboard or configuration. Do not post them to GitHub. No
Apple or Google credentials are needed. Both sources use their providers'
undocumented public web endpoints behind `PhotoSource`; either can change or
stop working. iCloud videos are skipped and expired iCloud image URLs are
renewed once by resynchronizing when needed.


### Experimental local ONNX Smart Focus

Choose **onnx** for `smart_focus_engine` in Home Assistant's app Configuration
and restart that app; choose **legacy** to go back. This pilot only changes
Smart Crop when there is no manual focus. It protects group faces first and
otherwise preserves the salient subject, with the existing Haar/detail fallback.
No change to the controller or album sources. New cached renders use a separate
key; original photos and manual selections stay unchanged. The models are
downloaded from pinned public sources with SHA-256 checks at local image build
time; inference itself is offline. The U²-Net-p export's exact conversion
provenance has not yet been established for commercial redistribution; see
THIRD_PARTY_NOTICES.md. Benchmark on the target Pi before enabling by default.

### Optional HQ dithering

Under Settings → Anzeige, select HQ – OpenDisplay. Standard remains the default. Try 100% for photographs; reduce strength for less mixed colours or set 0% to disable dithering. HQ uses Burkes error diffusion, measured colour matching, tone/gamut compression and two maximum Direct Binary Search passes. It runs locally on the server, not the ESP32. The measured Waveshare 7.3-inch profile is only a provisional starting point for EE04 and EE02; 13.3-inch specific and individual panel calibration are not yet verified. The preview uses measured RGB approximations and is not a physical display measurement. Original photos, crop and queue are unchanged; choose Standard to revert.

### Mobile dashboard loading

The preview starts with only status, the visible image and queue metadata. Photo library, queue images, local photos, schedule and diagnostics load when their tabs are opened. Mobile gallery batches are 24 instead of 60; background polling is limited to the visible tab and stops while the dashboard is hidden. E-paper rendering and device API are unchanged. The first uncached photo may still need downloading and full-quality conversion.
