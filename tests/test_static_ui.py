from html.parser import HTMLParser
from pathlib import Path
import unittest
from urllib.parse import urljoin
from PIL import Image


HTML = (
    Path(__file__).parents[1]
    / "epaper_photo_frame"
    / "app"
    / "frame_app"
    / "static"
    / "index.html"
).read_text(encoding="utf-8")


class StaticUiTests(unittest.TestCase):
    def test_brand_logo_preserves_the_accessible_heading_and_uses_ingress_path(self) -> None:
        self.assertIn('<h1>Forma</h1>', HTML)
        self.assertIn('class="app-brand-mark" aria-hidden="true"', HTML)
        self.assertIn('src="./forma-logo.png" width="68" height="68" alt=""', HTML)
        ingress = "http://example.test/api/hassio_ingress/token/"
        self.assertEqual(urljoin(ingress, "./forma-logo.png"), ingress + "forma-logo.png")
        path = Path(__file__).parents[1] / "epaper_photo_frame/app/frame_app/static/forma-logo.png"
        self.assertLess(path.stat().st_size, 20_000)
        with Image.open(path) as logo:
            self.assertEqual(logo.size, (320, 320))
            logo.verify()

    def test_image_quality_controls_are_present(self) -> None:
        for control_id in ("fitMode", "unusedArea", "smartBorder", "ditherStrength", "clearFocus",
                           "editCrop", "cropBox", "cropZoom", "saveCrop", "cancelCrop"):
            with self.subTest(control_id=control_id):
                self.assertIn(f'id="{control_id}"', HTML)
        for strength in ("0", "25", "50", "75", "100"):
            self.assertIn(f'<option value="{strength}"', HTML)

    def test_controller_simulator_uses_real_device_endpoints(self) -> None:
        for endpoint in (
            "api/device/config",
            "api/device/report",
            "api/device/${useNext ? 'next' : 'current'}.raw",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertIn(endpoint, HTML)
        self.assertIn("Authorization: 'Bearer '", HTML)
        self.assertIn('id="displayProfile"', HTML)
        self.assertIn("spectra_7_3_ee04", HTML)

    def test_dashboard_tabs_keep_controls_in_a_single_accessible_panel(self) -> None:
        class Dashboard(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.ids: dict[str, list[tuple[dict, str | None]]] = {}
                self.panel = None

            def handle_starttag(self, tag: str, attributes: list) -> None:
                attrs = dict(attributes)
                if attrs.get("role") == "tabpanel":
                    self.panel = attrs["id"]
                if node_id := attrs.get("id"):
                    self.ids.setdefault(node_id, []).append((attrs, self.panel))

        page = Dashboard()
        page.feed(HTML)
        self.assertTrue(all(len(entries) == 1 for entries in page.ids.values()))
        placement = {
            "frame": ("previewTitle", "preview", "queuePhoto", "clearFocus", "cropEditor", "cropBox"),
            "photos": ("libraryGrid", "favoriteLibraryPhotos"),
            "queue": ("slideCurrent", "slideNext", "libraryQueueList", "cancelQueuedPhoto"),
            "local": ("localUploadForm", "localLimitForm", "localGrid", "localQR"),
            "albums": ("album", "photos", "newPhotos", "lastSync", "sync", "albumMessage",
                       "removeFirstAlbum", "removeSecondAlbum"),
            "settings": ("scheduleForm", "frameInterval", "nightStart", "nightEnd",
                         "resetSchedule", "fitMode", "orientation", "ditherStrength",
                         "displayProfile", "apply", "displayMessage"),
            "tests": ("frameStatusList", "simulatorDetails", "deviceToken", "runCycle", "deviceLog",
                      "startSimulator", "stopSimulator"),
        }
        for tab, controls in placement.items():
            with self.subTest(tab=tab):
                tab_id, panel_id = f"tab-{tab}", f"panel-{tab}"
                button, _ = page.ids[tab_id][0]
                panel, _ = page.ids[panel_id][0]
                active = tab == "frame"
                self.assertEqual(button["role"], "tab")
                self.assertEqual(button["aria-controls"], panel_id)
                self.assertEqual(button["aria-selected"], str(active).lower())
                self.assertEqual(button.get("tabindex"), None if active else "-1")
                self.assertEqual(panel["role"], "tabpanel")
                self.assertEqual(panel["aria-labelledby"], tab_id)
                self.assertEqual("hidden" in panel, not active)
                self.assertEqual(panel["tabindex"], "0")
                for control in controls:
                    self.assertEqual(page.ids[control][0][1], panel_id)

    def test_leaving_tests_stops_the_simulator(self) -> None:
        self.assertIn("selected.id !== 'tab-tests' && simulator.running", HTML)
        self.assertIn("!event.currentTarget.open && simulator.running", HTML)
        self.assertIn("function stopSimulator()", HTML)
        self.assertIn("clearTimeout(simulator.timer)", HTML)

    def test_simulator_checks_raw_size_and_reports_lifecycle(self) -> None:
        self.assertIn("bytes.length !== config.raw_size_bytes", HTML)
        for status in ("awake", "displayed", "sleeping", "error"):
            self.assertIn(f"reportDevice('{status}'", HTML)
        self.assertIn("isNightTime(simulator.virtualTime, config)", HTML)


if __name__ == "__main__":
    unittest.main()
