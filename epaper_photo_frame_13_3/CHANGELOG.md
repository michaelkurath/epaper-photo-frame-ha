# Changelog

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

- Use the same opt-in local ONNX Smart Focus pilot as Forma 7.3.

## 0.6.21 - 2026-12-17

- Use the same Forma dashboard header and logo as the primary add-on.

## 0.6.20 - 2026-12-17

- Rename the companion **Forma Dashboard 13.3** and bring it to the same app/UI
  baseline as Forma Dashboard: gallery and queue, manual crop, iCloud and Google
  albums, local photos with quota and QR uploads, automatic border colour,
  and separated dashboard tabs.
- Keep the EE02 profile, app ID, device token, data directory and host port
  8081. No firmware change.

## 0.6.9 - 2026-12-13

- Add the independent 13.3-inch EE02 companion app.
- Reuse the tested 0.6.9 app code, with its own sidebar, storage, and device
  endpoint on host port 8081 by default. No changes to the original app.
