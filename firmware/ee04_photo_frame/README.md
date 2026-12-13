# EE04 / 7.3-inch controller firmware 0.2.4-ha

Controller firmware for this exact hardware combination:

- Seeed Studio XIAO ePaper Display Board EE04;
- XIAO ESP32-S3 Plus;
- 7.3-inch Spectra 6 panel, 800 x 480 pixels, P073_SP6;
- the Home Assistant ePaper Photo Frame App in this repository.

The 7.3-inch 50-pin panel requires EE04. It cannot be connected to the EE02
board intended for the 13.3-inch 60-pin panel. The Home Assistant App performs
photo selection, cropping, colour conversion and dithering. The controller
validates and displays the prepared six-colour RAW frame, reports its state,
and sleeps.

## What version 0.2.4-ha does

1. Connect to 2.4 GHz Wi-Fi.
2. Read and validate the exact `spectra_7_3_ee04` display profile, geometry,
   frame interval, server time and night window from `/api/device/config`.
3. Select 480 x 800 portrait or 800 x 480 landscape rotation from the server.
4. Download `current.raw` on boot or RESET, and `next.raw` after a KEY1
   press or a scheduled wake following a successful refresh.
5. Validate HTTP metadata, exactly 192,000 bytes, 384,000 pixels and every
   4-bit palette index before refreshing the panel.
6. Report `awake`, `displayed`, `sleeping`, or `error` to Home Assistant.
7. Use timer deep sleep between frames and sleep through the configured night
   window.

No incomplete download is sent to the physical display. The RAW stream is
written directly into the Seeed_GFX framebuffer; a second frame buffer is not
allocated.

## Arduino preparation

Use the current setup described by Seeed for EE04 and its ePaper examples. In
Arduino IDE install:

- Espressif ESP32 board support 3.3.11 with the XIAO ESP32-S3 Plus target;
- Seeed_GFX2 1.0.0 from Seeed's repository/library package;
- ArduinoJson 7.4.2 by Benoit Blanchon.

Select **OPI PSRAM: Enabled**. For useful first-start logs also select
**USB CDC On Boot: Enabled**.

The sketch explicitly selects **Seeed_ePaper_7INCH3_C** (P073_SP6) and the
matching server profile **spectra_7_3_ee04**. Do not edit Seeed_GFX2's global
setup. It uses the same explicit panel selection and BUSY retry as 0.2.1-ha.

In the Home Assistant App configuration select `spectra_7_3_ee04`, save, and
restart the App. The firmware refuses the 13.3-inch profile before initialising
or refreshing this panel.

## Configure and flash

1. Copy `secrets.example.h` to `secrets.h` in this folder.
2. Enter the 2.4 GHz Wi-Fi name and password.
3. Set `HOME_ASSISTANT_URL` to the Home Assistant machine's LAN address and
   fixed App port, for example `http://192.168.1.10:8080`. Do not use the
   Home Assistant Ingress/browser URL.
4. Enter the same device API token that is configured in the App.
5. Leave `ENABLE_DEEP_SLEEP` set to `false` for the first test.
6. With all power disconnected, seat and lock the supplied FPC/adapter cable
   exactly as documented for EE04 and the P073_SP6 panel. Then connect the XIAO
   by USB-C.
7. Open `ee04_photo_frame.ino`, compile, upload, and monitor Serial at
   115200 baud.

A successful first cycle prints Wi-Fi details, the selected rotation, a
validated 192,000-byte count, and the display refresh. It also appears under
controller telemetry in the App's Web UI. Only then change
`ENABLE_DEEP_SLEEP` to `true` and upload again.

## KEY1: next photo

Use the **first user button beside the green CHG LED**, labelled **KEY1** on
the EE04 PCB (GPIO2 / D1). The [Seeed EE04 button guide](https://wiki.seeedstudio.com/ee04_with_platformio/#user-button)
identifies the three active-low switches. No additional wiring is needed.

- One deliberate press requests the queued photo, or the next automatic
  selection when nothing is queued. The app clears the queue only after the
  controller confirms that the photo was refreshed.
- With deep sleep off (USB bench mode), press when the frame has finished
  refreshing. The firmware ignores contact bounce and does not repeat a
  held button or queue more presses during a refresh.
- With deep sleep on, KEY1 wakes the frame; the timer continues to work too.
  If KEY1 is still held when the frame goes back to sleep, it falls back to
  the timer for that cycle so a stuck switch cannot cause a wake loop.
- **RESET** still boots and reloads the current photo, unless a manually
  queued photo is pending. KEY1 and RESET both respect the night pause.
- The button is enabled by default. Set `#define ENABLE_NEXT_BUTTON false`
  in your local `secrets.h` to turn it off. No Home Assistant app update is
  required if the app already offers the photo queue.

For hardware validation, first test a queued and an automatic advance on
USB with deep sleep off. Verify that RESET reloads the same photo with no
manual queue, one held press gives only one change, and a night-window
press does not refresh. Then enable deep sleep and confirm two short KEY1
presses can each wake and refresh from sleep, with a release between them.
Check a scheduled wake still works without a press. The bench checks can
be done before installing a battery, but don't flash again if planning
to roll in the battery test at the same time.

## Battery voltage check (optional)

1. Use Home Assistant app 0.6.6 or later. Copy your existing local `secrets.h`
   into this sketch folder; do not commit or share it.
2. After a suitable protected battery and its connector polarity have been
   verified, add `#define ENABLE_BATTERY_TELEMETRY true` to `secrets.h`.
   This flag defaults to off when omitted.
3. Flash using USB **with the battery disconnected**. Unplug USB and switch
   the board off before connecting the separately charged battery. Switch on.
4. In Home Assistant, check **Fotorahmen → Letzte Akkuspannung**. Verify the
   report time updates at the next wake/RESET and survives the following
   display and sleep reports. Queue a different photo to confirm the battery
   powers a real refresh, not just retained ink.
5. During the first hardware validation, compare the reported voltage to a
   multimeter reading taken safely at the battery terminals. Investigate
   a persistent difference over roughly 0.15 V before using the value to
   make decisions. Do not discharge the pack to test an artificial threshold.

This uses the [Seeed EE04 voltage-sense circuit](https://wiki.seeedstudio.com/epaper_ee04/#user-battery-on-xiao-epaper-display-boardesp32-s3---ee04):
GPIO6 enables the divider briefly on each existing wake; ADC1/GPIO1 reads its
midpoint before Wi-Fi connects. The EE04 v1.2 schematic uses a 10 kΩ + 10 kΩ
divider, so the code doubles the calibrated midpoint voltage. Resistor and
ADC tolerances still apply. Out-of-range/noisy samples are omitted. The
firmware does not infer percentage, confirm a connected pack from voltage,
change charging settings or add a wake. Do not use USB charging with an
unverified board/pack combination.

## On-screen low-battery warning (optional)

`LOW_BATTERY_BADGE_MV` in your local `secrets.h` defaults to **0 (off)**, also
when omitted. Leave it off until you have validated the reading and chosen a
threshold for your actual battery. After that, set it to that voltage in
millivolts. The accepted setting range reflects the sensing code, not safe
operating limits for a battery.

At or below the configured threshold, a valid reading adds **CHARGE SOON**
in the top-right corner of the next successfully refreshed photo. The rest
of the photo is unchanged. A later refresh above the threshold removes the
badge; an invalid sample does not draw it. Normal timer, KEY1, and RESET
refreshes can carry the badge; the night window never triggers an extra
refresh. The badge is applied on the frame only and does not modify the
original image or the Home Assistant preview. It can be used with or without
voltage reporting to Home Assistant.

The BAT reading alone cannot distinguish an installed battery from a
USB-influenced reading. Verify the behaviour on the actual pack with USB
disconnected. The warning does not change charging, cut-off, or sleep
behaviour. Do not deliberately drain the pack just to trigger it.

## Safety and network scope

- Disconnect USB and battery power before inserting or removing the panel
  cable.
- Keep the panel flat and avoid pressure or twisting.
- This firmware uses HTTP on the trusted local network. The bearer token is
  therefore not protected against someone already able to sniff that LAN.
  Do not expose port 8080 to the internet. Local TLS can be added later.
- A failed cycle waits 15 minutes before retrying so a network outage cannot
  drain the battery with a tight reboot loop.

## Deferred until the first hardware test

- confirmation of refresh timing and rotation on the physical P073_SP6 panel;
- hardware confirmation of KEY1 wake, debounce and case access;
- physical battery-voltage calibration and confirmation of the badge threshold;
- optional orientation sensor;
- captive-portal provisioning and OTA updates;
- throughput optimisations based on measured EE04 transfer times.

These features do not change the server protocol and can be added later. For
the 13.3-inch 1200 x 1600 panel, use EE02 and the sibling
`firmware/ee02_photo_frame` sketch.
