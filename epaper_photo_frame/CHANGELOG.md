# Changelog

## Unreleased

## 0.6.26 - 2027-01-01

- Apply the selected solid Spectra 6 border ink to all padded photos, including manual crops and whole-photo mode.
- Automatic colour samples the original visible photo edge before enhancement; regenerate old cached renders.
- No firmware update required.

## 0.6.25 - 2027-01-01

- Make tabs opaque, high-contrast and independent of system light/dark appearance.
- Paint navigation and selected panel before loading tab data; avoid touch focus/scroll side effects.
- Mobile WebKit tests verify the actual rendered label pixels before any interaction.

## 0.6.24 - 2027-01-01

- Load the visible photo first; defer hidden gallery, queue images, settings and diagnostics.
- Mobile gallery uses 24 photos per page. Poll only while the relevant tab is visible.

## 0.6.23 - 2027-01-01

- Optional OpenDisplay HQ dithering, selectable in the dashboard. Existing conversion remains default.
- Six-colour measured starting palette; no firmware update required.

## 0.6.22 - 2027-01-01

- Opt-in local ONNX Smart Focus: UltraFace for people, U²-Net-p for salient
  objects, legacy fallback. Manual crops and border/dithering remain unchanged.
- No ESP32 update or image upload to a third-party AI service.

## 0.6.21 - 2026-12-17

- Show the Forma logo in the dashboard header, without an external image request.

## 0.6.20 - 2026-12-17

- Show **Forma Dashboard** as the primary Home Assistant add-on and sidebar
  name. Existing installations keep the same ID, settings and stored photos.

## 0.6.19 - 2026-12-17

- Open on a simpler preview; give the photo library and queue their own tabs.
- Rename Alben to Cloud-Alben. Move frame status and the collapsed simulator to Diagnose.

## 0.6.18 - 2026-12-17

- Smart Crop can fill its free area with a solid Spectra 6 colour picked from the
  adjacent photo edges. White remains the default; no change to the crop or firmware.

## 0.6.17 - 2026-12-17

- Remove either shared album link from **Alben**, without touching the other
  source, local photos or the original cloud album.

## 0.6.16 - 2026-12-17

- Add local family photo upload and administration with an adjustable storage
  limit, deletion and a revocable, locally generated QR invitation.
- Mix local photos with existing Google Photos and iCloud albums without
  changing the controller firmware.

## 0.6.15 - 2026-12-17

- Read iCloud albums that provide only originals and JPEG thumbnails, and distinguish connection, sharing and formatting problems without exposing links.

## 0.6.14 - 2026-12-17

- Both **Alben** fields now recognize Google Photos and public iCloud Shared Album links automatically. Existing album links are kept. No firmware update.

## 0.6.13 - 2026-12-15

- Enlarge the manual crop beyond 100%, or fit the entire photo in one step while keeping the display aspect ratio and white padding.

## 0.6.12 - 2026-12-15

- Let the manual framing box extend past the source photo. Empty areas stay pure white on the preview and the frame.

## 0.6.11 - 2026-12-15

- Browse the full synced photo library and mark favourites in the **Fotos** tab.
- Build and reorder a persistent queue of upcoming photos by drag and drop or
  with move buttons. The current photo stays in place until the frame refreshes.
- This update only changes the 7.3-inch Home Assistant app. No firmware update.

## 0.6.10 - 2026-12-14

- Pick a per-photo manual crop directly on the uncropped portrait or landscape
  preview, with a moveable frame and adjustable size. The saved image keeps the
  physical display ratio and can be reset to automatic framing.
- Keep old focus points intact. The edit changes Home Assistant only, not the
  firmware, the slideshow timing, or the photo queue.

## 0.6.9 - 2026-12-13

- Add or replace both Google Photos links under **Alben**. Existing links
  are carried forward; the first app configuration link remains the fallback
  until replaced in the dashboard. Fresh installs can leave it unset.
- Validate a replacement before switching, without exposing stored share
  URLs in the dashboard or API. No firmware changes.

## 0.6.8 - 2026-12-13

- Add an optional second Google Photos share link under **Alben**. Both albums
  feed one slideshow, without repeating overlapping photos.
- Sync albums independently and keep each last readable copy if sync is
  incomplete or fails. Existing settings, photo history and the queue migrate.
- The new link stays on Home Assistant. No change to the display firmware.

## 0.6.7 - 2026-12-13

- Split the dashboard into Fotos, Alben, Einstellungen and Tests. Keep the
  current/next photos and queue on the default tab.
- Move album sync and display settings into their own tabs. Stop automatic
  simulator cycles when leaving Tests. No photo sources or device API changes.

## 0.6.6 - 2026-12-13

- Show the last reported EE04 battery voltage with its own timestamp.
- Add optional, read-only EE04 voltage sampling to firmware 0.2.2-ha.
  Older firmware and EE02 are unchanged; no percentages or alerts.

## 0.6.5 - 2026-12-13

- Use detected faces or a manual focus in borderless Fill. Smart Crop can
  zoom out to keep faces and avoid destructive crops when detection fails.
- Use the original photo coordinates for manual focus, even after zooming or
  adding borders. Explain the three crop modes in the dashboard.

## 0.6.4 - 2026-12-13

- Show the last confirmed frame photo and the next planned photo side by side.
- Automatically plan the next photo, persist it through restarts and retries,
  and advance only after a physical display confirmation. Manual choices can
  still override one refresh. Preview browsing and simulation do not alter the
  real slideshow.

## 0.6.3 - 2026-12-12

- Show physical frame contact, confirmed photo refreshes, and errors without
  including simulator activity.
- Queue the previewed photo for the next eligible hardware refresh; retain it
  across retries and app restarts until the physical frame confirms display.

## 0.6.2 - 2026-12-12

- Add dashboard controls for the photo interval and night pause, with
  persistent settings and a return to the app's configured defaults.
- Collapse the controller simulator under Advanced and stop its automatic
  cycles when the section is closed.

## 0.6.1 - 2026-08-26

- Identify the copyright holder by full name and declare the MIT license in
  the Python package metadata.
- Add security-reporting guidance and explicit local-network limitations.
- Document bundled, runtime, and firmware third-party components and their
  upstream licenses.
- Add weekly automated dependency update checks for Python, Docker, and GitHub
  Actions dependencies.
- Update the Home Assistant base image to 3.24 and refresh the Python and
  GitHub Actions dependencies.
- Install container dependencies from the shared requirements file instead of
  duplicating version pins in the Dockerfile.
- Build and start the complete Home Assistant container in CI and verify its
  public health endpoint.
- Group future Python and GitHub Actions dependency updates into fewer pull
  requests.

## 0.6.0 - 2026-08-25

- Add selectable `spectra_7_3_ee04` and `spectra_13_3_ee02` hardware profiles.
- Render the 7.3-inch panel at 800 x 480 or 480 x 800 with an exact 192,000-byte
  packed RAW frame while preserving the 13.3-inch 960,000-byte format.
- Keep existing installations on the 13.3-inch profile by default.
- Add an EE04/P073_SP6 firmware variant and validate the server profile before
  any physical display refresh.
- Separate rendered-frame caches by display profile and show the active panel
  and resolution in the dashboard and controller simulator.
- Keep pixel iteration compatible with both the pinned Pillow 11.3 release and
  newer Pillow versions.

## 0.5.0 - 2026-08-25

- Add selectable 0%, 25%, 50%, 75%, and 100% dithering strengths.
- Use a softened Floyd-Steinberg source at partial strengths to reduce visible
  grain while retaining smoother photographic colour transitions.
- Apply the existing gentle contrast and colour enhancement consistently to
  Smart Crop, Cover, and Contain modes.
- Persist the dashboard selection and isolate every quality level in the
  rendered-frame cache.

## 0.4.2 - 2026-08-25

- Add a persistent 0–40% setting for unused display area in Smart Crop mode.
- Expose convenient percentage choices directly in the dashboard.
- Include the selected percentage in render cache keys so each setting is
  rendered independently.
- Keep 15% as the recommended default and allow 0% for a borderless crop.

## 0.4.1 - 2026-08-25

- Keep the complete photo when Contain already uses at least 85% of the screen.
- When more space would be unused, crop only enough to reach 85% coverage
  instead of zooming all the way to a borderless frame.
- Preserve face-aware and manual focus positioning within the gentler crop.
- Invalidate old rendered-frame cache keys so upgraded installations immediately
  use the new crop behaviour.

## 0.4.0 - 2026-08-25

- Replace the PNG API demo with a stateful, accelerated controller simulator.
- Validate the exact packed RAW data path used by the future ESP32 firmware.
- Simulate wake-up, configured night pauses, display refresh, and deep sleep.
- Add authenticated device telemetry and persist the latest controller state.
- Expose protocol version, RGB palette, expected RAW size, ETag, and frame size
  metadata through the device API.

## 0.3.1 - 2026-08-25

- Bundle the OpenCV Haar cascade because Alpine's `py3-opencv` package does not
  include the `cv2.data` cascade directory.
- Fall back to detail-aware Smart Crop if face detection is unavailable.
- Return and display useful JSON errors instead of a browser JSON parse error.

## 0.3.0 - 2026-08-25

- Add local OpenCV face detection and detail-aware Smart Crop.
- Keep groups of detected faces visible or fall back to the full image.
- Add persistent per-photo manual focus points through the dashboard.
- Apply gentle contrast and colour optimisation before six-colour conversion.

## 0.2.1 - 2026-08-25

- Add an in-dashboard controller simulator for the token-protected device API.
- Show controller configuration, frame identity, format, and download size.

## 0.2.0 - 2026-08-25

- Add previous, next, and random-photo controls to the dashboard.
- Show the active portrait/landscape and cover/contain settings in the dashboard.

## 0.1.2 - 2026-08-25

- Avoid the AppArmor-blocked Nginx ownership change during startup.
- Send early Nginx startup diagnostics directly to standard error.

## 0.1.1 - 2026-08-24

- Run Nginx with its PID, logs and temporary files in writable locations so
  the App starts correctly under the Home Assistant container permissions.

## 0.1.0 - 2026-08-24

- Initial Home Assistant App scaffold.
- Public Google Photos adapter with paginated RPC extraction.
- SQLite catalogue, new-photo-first selection, and no immediate repeats.
- Six-colour PNG and packed 4-bit RAW output.
- Ingress dashboard plus isolated token-protected device API.
