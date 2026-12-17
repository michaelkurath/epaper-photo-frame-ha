# Forma: ePaper photo frames for Home Assistant

A Home Assistant App repository for a battery-powered Spectra 6 photo frame.
It supports the 7.3-inch 800 x 480 panel with EE04 and the 13.3-inch
1200 x 1600 panel with EE02. Each app reads up to two publicly shared albums
from Google Photos or iCloud, caches metadata and images, converts photos to
the six-colour display palette, and serves the next frame to its ESP32 controller.

Add or replace both share links through **Cloud-Alben** in the Home Assistant sidebar.
Existing first-album configuration is still used until replaced. The device API
token stays in the app configuration; never commit the token or a share link.

Both apps also support local uploads without a cloud album, including a revocable QR invitation for family members on the home network.

## Project names

**Forma** is the project. **Forma Dashboard** is the Home Assistant app and
web interface. **Forma Firmware** is the code running on the ESP32.
**Forma 7.3** is the EE04 frame; **Forma 13.3** is the planned EE02 frame.
The technical slugs, sketch paths and firmware identifiers are unchanged.

## Repository layout

- `epaper_photo_frame/`: installable Home Assistant App
- `firmware/ee02_photo_frame/`: EE02 firmware for the 13.3-inch panel
- `firmware/ee04_photo_frame/`: EE04 firmware for the 7.3-inch panel
- `firmware/tests/`: hardware-independent controller logic tests
- `tests/`: parser, selection and image-pipeline tests
- `.github/workflows/`: GitHub Actions checks

See [epaper_photo_frame/DOCS.md](epaper_photo_frame/DOCS.md) for installation
and configuration. The controller folders contain the exact hardware profile,
Arduino setup, first-flash instructions, and safety notes for each panel.

Add the public repository
`https://github.com/michaelkurath/epaper-photo-frame-ha` directly to the Home
Assistant App store. For local development, deployment through Samba's
`local_apps` share remains available as an alternative.

## Run two frames on one Home Assistant host

Keep the original app for the existing 7.3-inch frame. Install the separate
**Forma Dashboard 13.3** companion when the EE02 frame is ready. Each has its
own albums, schedule, queue and device token; the companion's default host
port is 8081 instead of 8080. See the
[companion setup and bench checks](epaper_photo_frame_13_3/DOCS.md).

## Firmware updates over Wi-Fi

Forma 7.3 (EE04) has an opt-in [signed OTA pilot](docs/forma-ee04-ota.md).
It requires a one-time USB bootstrap; Forma 13.3 is unaffected.

## Security

The controller API on port `8080` currently uses HTTP with a bearer token and
is intended only for a trusted local network. Do not forward this port through
a router or expose it to the internet. See [SECURITY.md](SECURITY.md) for the
supported-version policy and private vulnerability-reporting instructions.

## License and third-party software

Original project code is licensed under the [MIT License](LICENSE), copyright
2026 Michael Kurath. Direct dependencies, build-time firmware libraries, and
the bundled OpenCV face-detector data retain their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Home Assistant, Google Photos, Seeed Studio, Spectra, Arduino, ESP32, and other
names are used only to identify compatible products and services. This
independent project is not endorsed by or affiliated with their respective
owners.
