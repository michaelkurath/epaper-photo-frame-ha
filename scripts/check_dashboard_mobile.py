"""Headless WebKit/iPhone viewport regression for the dashboard's network behaviour.

Run with Python Playwright and WebKit installed:
    python -m playwright install webkit
    python scripts/check_dashboard_mobile.py [--baseline OLD_INDEX_HTML]

Fixture responses are entirely synthetic; the real dashboard JS runs in WebKit.
The test counts network requests, not actual Raspberry Pi or iPhone timings.
"""
from __future__ import annotations

import argparse
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "epaper_photo_frame/app/frame_app/static"
ORIGIN = "http://forma.test"
ALL_IDS = [f"photo-{n:03}" for n in range(72)]


def img_bytes(fmt):
    buf = BytesIO()
    Image.new("RGB", (64, 40), (220, 100, 50)).save(buf, fmt)
    return buf.getvalue()


PNG, JPG = img_bytes("PNG"), img_bytes("JPEG")


class Fixture:
    def __init__(self, page, html):
        self.requests = Counter()
        self.preview = ALL_IDS[0]
        self.order = ALL_IDS[1:3]
        self.manual = None
        self.errors = []
        self.status = dict(
            display_model="spectra_7_3_ee04", width=800, height=480,
            orientation="landscape", fit_mode="smart", smart_unused_percent=15,
            smart_border="white", dither=True, dither_strength=100, dither_engine="hq",
            albums=[dict(configured=False, photo_count=0)] * 2,
            photo_count=len(ALL_IDS), new_photo_count=0,
        )
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.add_init_script("""
          window.formaTestIntervals = [];
          const realInterval = window.setInterval;
          window.setInterval = function(callback, delay, ...args) {
            window.formaTestIntervals.push(() => callback(...args));
            return realInterval(callback, delay, ...args);
          };
        """)
        def route_handler(route):
            request = route.request
            parsed = urlsplit(request.url)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path == "/":
                route.fulfill(content_type="text/html", body=html)
                return
            if path == "/forma-logo.png":
                route.fulfill(content_type="image/png", body=PNG)
                return
            if not path.startswith("/api/"):
                route.fulfill(status=404)
                return
            self.requests[path] += 1
            payload = None
            if path == "/api/status":
                payload = self.status
            elif path == "/api/preview.png":
                route.fulfill(content_type="image/png", body=PNG, headers={
                    "X-Frame-Id": self.preview, "X-Frame-Map": "[0,0,1,1,0,0,1,1]"
                })
                return
            elif path == "/api/slideshow":
                payload = dict(current_photo_id=ALL_IDS[0], next_photo_id=self.manual or ALL_IDS[1],
                               next_mode="manual" if self.manual else "automatic")
            elif path.startswith("/api/slideshow/"):
                route.fulfill(content_type="image/png", body=PNG)
                return
            elif path == "/api/photos":
                offset = int(query["offset"][0])
                limit = int(query["limit"][0])
                payload = dict(total=len(ALL_IDS), items=[
                    dict(photo_id=i, favorite=False) for i in ALL_IDS[offset:offset+limit]
                ])
            elif path.endswith("/thumbnail.jpg"):
                route.fulfill(content_type="image/jpeg", body=JPG)
                return
            elif path == "/api/photo-queue/order":
                if request.method == "PUT":
                    self.order = request.post_data_json["photo_ids"]
                payload = dict(photo_ids=self.order)
            elif path == "/api/photo-queue":
                self.manual = request.post_data_json["photo_id"] if request.method == "PUT" else None
                payload = dict(photo_id=self.manual)
            elif path == "/api/frame/select":
                self.preview = request.post_data_json["photo_id"]
                payload = dict(photo_id=self.preview)
            elif path == "/api/display":
                data = request.post_data_json
                self.status.update(data)
                payload = self.status
            elif path == "/api/frame-status":
                payload = dict(devices=[], server_time=0)
            elif path == "/api/schedule":
                payload = dict(frame_interval_hours=4, night_start="23:00", night_end="07:00", uses_dashboard_settings=False)
            elif path == "/api/local-photos":
                payload = dict(photos=[], used_bytes=0, limit_bytes=268435456, max_upload_bytes=12582912, enabled=False)
            if payload is None:
                route.fulfill(status=404, content_type="application/json", body="{}")
            else:
                route.fulfill(content_type="application/json", body=json.dumps(payload))
        page.route(ORIGIN + "/**", route_handler)

    def snapshot(self):
        return dict(self.requests)



def check_first_paint(browser, device, html):
    """Inspect real rendered text pixels before any tap and with JS disabled."""
    for scheme in ("light", "dark"):
        page = browser.new_page(**device, color_scheme=scheme, java_script_enabled=False)
        page.set_content(html, wait_until="domcontentloaded")
        tabs = page.locator(".tabs [role=tab]")
        assert tabs.count() == 7
        nav = page.locator(".tabs")
        nav_box = nav.bounding_box()
        screenshot = Image.open(BytesIO(nav.screenshot(scale="css"))).convert("RGB")
        width = page.viewport_size["width"]
        for idx in range(7):
            tab = tabs.nth(idx)
            box = tab.bounding_box()
            assert box and box["width"] >= 90 and box["height"] >= 44, (scheme, box)
            assert box["x"] >= 0 and box["x"] + box["width"] <= width + 1, box
            fg = (23, 32, 41) if idx == 0 else (246, 244, 238)
            bg = (255, 204, 51) if idx == 0 else (49, 68, 83)
            x = round(box["x"] - nav_box["x"])
            y = round(box["y"] - nav_box["y"])
            crop = screenshot.crop((x + 3, y + 3, x + round(box["width"]) - 3, y + round(box["height"]) - 3))
            def count_near(rgb):
                pixels = getattr(crop, "get_flattened_data", crop.getdata)()
                return sum(1 for px in pixels if max(abs(a-b) for a,b in zip(px,rgb)) <= 24)
            # Ensure both opaque background and actual glyph pixels are painted,
            # not just that computed styles say they should be visible.
            assert count_near(bg) > 100 and count_near(fg) > 8, (scheme, idx, box)
        print(f"First paint: 7 visible labels, {width}px, system {scheme}, JavaScript disabled")
        page.close()


def run(browser, device, html, verify):
    page = browser.new_page(**device)
    fixture = Fixture(page, html)
    page.goto(ORIGIN + "/")
    page.wait_for_function("document.getElementById('preview').naturalWidth > 0 && !document.getElementById('queuePhoto').disabled")
    page.wait_for_timeout(500)
    startup = fixture.snapshot()
    total = sum(startup.values())
    thumbnails = sum(n for path,n in startup.items() if path.endswith("/thumbnail.jpg"))
    print(f"{'After' if verify else 'Before'}: {total} API/image requests, {thumbnails} thumbnails: "
          f"{ {k:v for k,v in startup.items() if not k.endswith('/thumbnail.jpg')} }")
    if not verify:
        page.close()
        return total
    assert startup == {"/api/status":1, "/api/preview.png":1, "/api/slideshow":1}, startup
    assert page.locator("#preview").is_visible()
    assert page.locator("#editCrop").is_enabled()
    # Rapid taps must update the selection immediately and must not launch
    # off-screen tab requests before the next paint.
    page.evaluate("""() => {
      document.getElementById('tab-settings').click();
      document.getElementById('tab-tests').click();
      document.getElementById('tab-frame').click();
    }""")
    page.wait_for_timeout(150)
    assert page.locator("#panel-frame").is_visible()
    assert fixture.requests["/api/schedule"] == 0 and fixture.requests["/api/frame-status"] == 0
    # Photos opens only when requested, with a smaller mobile page.
    page.locator("#tab-photos").click()
    page.wait_for_function("document.querySelectorAll('#libraryGrid article').length === 24")
    assert "24 von 72" in page.locator("#librarySummary").inner_text()
    page.locator("#libraryMore").click()
    page.wait_for_function("document.querySelectorAll('#libraryGrid article').length === 48")
    assert fixture.requests["/api/photos"] == 2
    # Selecting a photo goes back to preview without a second gallery page load.
    page.locator("#libraryGrid button[aria-label='Vorschau öffnen: photo-003']").click()
    page.wait_for_function("document.getElementById('tab-frame').getAttribute('aria-selected')==='true' && !document.getElementById('queuePhoto').disabled")
    assert fixture.preview == "photo-003"
    assert fixture.requests["/api/photos"] == 2
    page.locator("#queuePhoto").click()
    page.wait_for_function("!document.getElementById('previewQueueMessage').hidden")
    assert fixture.manual == "photo-003"
    # Queue pictures are still deferred until the queue tab is opened.
    assert fixture.requests["/api/slideshow/current.png"] == 0
    page.locator("#tab-queue").click()
    page.wait_for_function("!document.getElementById('slideCurrent').hidden && !document.getElementById('slideNext').hidden")
    assert page.locator("#libraryQueueList li").count() == 2
    page.locator("#libraryQueueList button[aria-label='Nach unten: photo-001']").click()
    page.wait_for_function("document.querySelector('#libraryQueueList li').dataset.libraryPhoto === 'photo-002'")
    assert fixture.order == ["photo-002","photo-001"]
    # Settings and diagnostics load on their respective tab only.
    assert fixture.requests["/api/schedule"] == 0 and fixture.requests["/api/frame-status"] == 0
    page.locator("#tab-settings").click()
    page.wait_for_function("!document.getElementById('scheduleFields').disabled")
    assert fixture.requests["/api/schedule"] == 1
    old_previews = fixture.requests["/api/preview.png"]
    page.locator("#ditherEngine").select_option("legacy")
    page.locator("#apply").click()
    page.wait_for_function("document.getElementById('displayMessage').textContent === 'Bildoptionen gespeichert.'")
    assert fixture.requests["/api/preview.png"] == old_previews
    page.locator("#tab-frame").click()
    page.wait_for_function("!document.getElementById('editCrop').disabled")
    assert fixture.requests["/api/preview.png"] == old_previews + 1
    page.locator("#tab-tests").click()
    page.wait_for_function("document.getElementById('frameStatusMessage').textContent.includes('Noch keine Meldung')")
    assert fixture.requests["/api/frame-status"] == 1
    page.locator("#tab-local").click()
    page.wait_for_function("document.getElementById('localUsage').textContent.includes('MiB')")
    assert fixture.requests["/api/local-photos"] == 1
    # Simulate idle and foreground after arriving back at the preview.
    page.locator("#tab-frame").click()
    page.wait_for_timeout(150)
    before = fixture.snapshot()
    page.evaluate("window.formaTestIntervals.forEach(f => f())")
    page.wait_for_timeout(250)
    assert {k: v-before.get(k,0) for k,v in fixture.snapshot().items() if v != before.get(k,0)} == {"/api/slideshow":1}
    page.evaluate("Object.defineProperty(document, 'hidden', { configurable: true, value: true }); window.formaTestIntervals.forEach(f => f())")
    page.wait_for_timeout(200)
    assert fixture.requests["/api/slideshow"] == before["/api/slideshow"] + 1
    assert not fixture.errors, fixture.errors
    page.close()
    return total


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    with sync_playwright() as p:
        browser = p.webkit.launch()
        if args.baseline:
            run(browser, p.devices["iPhone 13"], args.baseline.read_text(), False)
        html = (STATIC/"index.html").read_text()
        check_first_paint(browser, p.devices["iPhone 13"], html)
        small = dict(p.devices["iPhone 13"])
        small["viewport"] = {"width": 320, "height": 568}
        check_first_paint(browser, small, html)
        run(browser, p.devices["iPhone 13"], html, True)
        browser.close()
        print("Mobile WebKit dashboard checks passed.")
