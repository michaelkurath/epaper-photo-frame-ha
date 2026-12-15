from __future__ import annotations

import asyncio
import json
from io import BytesIO
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode, urlsplit

from PIL import Image

from frame_app.config import Settings
from frame_app.main import app, lifespan
from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.service import FrameService
from frame_app.storage import Catalogue


TOKEN = "fixture-device-token"
ALBUM = AlbumSnapshot("fixture", "Fixture", tuple(
    SourcePhoto(photo, f"https://lh3.googleusercontent.com/{photo}")
    for photo in ("red", "blue")
))


async def request(method, path, *, payload=None, device=False, simulator=False):
    headers = []
    if payload is not None:
        headers.append((b"content-type", b"application/json"))
    if device:
        headers.append((b"authorization", f"Bearer {TOKEN}".encode()))
    if simulator:
        headers.append((b"x-frame-simulator", b"1"))
    address = urlsplit(path)
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": address.path, "query_string": address.query.encode(),
        "headers": headers, "server": ("testserver", 80),
    }
    events = []
    request_sent = False
    response_complete = asyncio.Event()

    async def receive():
        nonlocal request_sent
        if request_sent:
            # File responses may listen for a client disconnect while streaming.
            await response_complete.wait()
            return {"type": "http.disconnect"}
        request_sent = True
        return {
            "type": "http.request",
            "body": json.dumps(payload).encode() if payload is not None else b"",
            "more_body": False,
        }

    async def send(event):
        events.append(event)
        if event["type"] == "http.response.body" and not event.get("more_body", False):
            response_complete.set()

    await app(scope, receive, send)
    body = b"".join(event.get("body", b"") for event in events)
    hs = dict(events[0]["headers"])
    if hs[b"content-type"].startswith(b"application/json"):
        body = json.loads(body)
    return events[0]["status"], hs, body


class PhotoQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.settings = Settings(
            album_url="https://photos.google.com/share/fixture?key=test",
            api_token=TOKEN,
            data_dir=self.folder,
        )
        self.catalogue = Catalogue(self.folder / "catalogue.sqlite3")
        self.catalogue.sync(ALBUM)
        self.addCleanup(patch.stopall)
        patch.object(Settings, "load", return_value=self.settings).start()
        patch.object(FrameService, "background_sync", lambda _: asyncio.Event().wait()).start()

        async def render(frame_service, photo):
            png = self.folder / f"{photo.id}.png"
            raw = self.folder / f"{photo.id}.raw"
            png.write_bytes(b"fixture-png")
            raw.write_bytes(photo.id.encode())
            return png, raw

        patch.object(FrameService, "_ensure_render", render).start()

    async def queue(self, photo_id):
        code, _, data = await request("PUT", "/api/photo-queue", payload={"photo_id": photo_id})
        self.assertEqual((code, data), (200, {"photo_id": photo_id}))

    async def check_queue(self, photo_id):
        code, _, data = await request("GET", "/api/photo-queue")
        self.assertEqual((code, data), (200, {"photo_id": photo_id}))

    async def report(self, frame_id, status="displayed", device_id="ee04-fixture"):
        code, _, _ = await request("POST", "/api/device/report", device=True, payload={
            "frame_id": frame_id, "device_id": device_id, "status": status,
        })
        self.assertEqual(code, 200)

    async def slideshow(self):
        code, _, state = await request("GET", "/api/slideshow")
        self.assertEqual(code, 200)
        return state

    async def slide_image(self, slot, photo_id):
        query = urlencode({"photo_id": photo_id})
        return await request("GET", f"/api/slideshow/{slot}.png?{query}")

    async def test_gallery_favorite_and_ordered_queue_persist_and_advance_after_ack(self):
        path = "/api/photo-queue/order"
        async with lifespan(app):
            code, _, page = await request("GET", "/api/photos?limit=1")
            self.assertEqual((code, page["total"], len(page["items"])), (200, 2, 1))
            self.assertEqual((await request("PUT", "/api/photos/red/favorite",
                                            payload={"favorite": True}))[0], 200)
            self.assertEqual((await request("PUT", path, payload={"photo_ids": ["red", "blue"]}))[0], 200)
            self.assertEqual((await request("PUT", path, payload={"photo_ids": ["red", "red"]}))[0], 422)
            self.assertEqual((await request("PUT", path, payload={"photo_ids": ["unknown"]}))[0], 404)
            with patch.object(FrameService, "_download", AsyncMock(side_effect=lambda _, p:
                              Image.new("RGB", (800, 640), "red").save(p, format="PNG"))):
                code, _, body = await request("GET", "/api/photos/blue/thumbnail.jpg")
                self.assertEqual(code, 200)
                with Image.open(BytesIO(body)) as image:
                    self.assertEqual(image.format, "JPEG")
                    self.assertLessEqual(image.width, 320)

        async with lifespan(app):
            _, _, favorites = await request("GET", "/api/photos?favorites_only=true")
            self.assertEqual(favorites["items"], [{"photo_id": "red", "favorite": True}])
            self.assertEqual((await request("GET", path))[2], {"photo_ids": ["red", "blue"]})
            code, headers, raw = await request("GET", "/api/device/current.raw", device=True)
            self.assertEqual((code, raw), (200, b"red"))
            delivery = headers[b"x-frame-id"].decode()
            await self.report(delivery, status="error")
            self.assertEqual((await request("GET", path))[2], {"photo_ids": ["red", "blue"]})
            await self.report(delivery)
            await self.report(delivery)
            stale_edit = await request("PUT", path, payload={
                "photo_ids": ["blue", "red"], "expected_photo_ids": ["red", "blue"],
            })
            self.assertEqual(stale_edit[0], 409)
            self.assertEqual((await request("GET", path))[2], {"photo_ids": ["blue"]})
            self.assertEqual((await self.slideshow())["next_photo_id"], "blue")
            code, _, selected = await request("POST", "/api/frame/select", payload={"photo_id": "red"})
            self.assertEqual((code, selected), (200, {"photo_id": "red"}))
            self.assertEqual((await self.slideshow())["next_photo_id"], "blue")

    async def test_hardware_get_and_post_hold_queue_through_restart_until_display_ack(self):
        async with lifespan(app):
            await self.queue("blue")
        async with lifespan(app):
            await self.check_queue("blue")
            result = await request("GET", "/api/device/current.raw")
            self.assertEqual(result[0], 401)
            code, headers, raw = await request("GET", "/api/device/current.raw", device=True)
            self.assertEqual((code, raw), (200, b"blue"))
            delivery = headers[b"x-frame-id"]
            self.assertTrue(delivery.startswith(b"queue-"))
            code, headers, raw = await request("POST", "/api/device/next.raw", device=True)
            self.assertEqual((code, headers[b"x-frame-id"], raw), (200, delivery, b"blue"))
            await self.report(delivery.decode(), status="error")
            await self.check_queue("blue")
            await self.report(delivery.decode(), device_id="browser-simulator")
            await self.check_queue("blue")
            await self.report(delivery.decode())
            await self.check_queue(None)
            self.assertEqual(self.catalogue.get_state("current_photo_id"), "blue")
            _, _, status = await request("GET", "/api/frame-status")
            [device] = status["devices"]
            self.assertEqual(device["frame_id"], "blue")
            self.assertIsNotNone(device["last_displayed_at"])

    async def test_late_ack_cannot_clear_new_selection_even_for_same_photo(self):
        async with lifespan(app):
            await self.queue("blue")
            _, headers, _ = await request("GET", "/api/device/current.raw", device=True)
            old_delivery = headers[b"x-frame-id"].decode()
            for photo in ("red", "blue"):
                await self.queue(photo)
                await self.report(old_delivery)
                await self.check_queue(photo)
            self.assertNotEqual(self.catalogue.queued_photo()["delivery_id"], old_delivery)

    async def test_cancel_album_removal_and_simulator_isolation(self):
        async with lifespan(app):
            await self.queue("blue")
            for method, path in (("GET", "/api/device/current.raw"), ("POST", "/api/device/next.raw")):
                _, headers, _ = await request(method, path, device=True, simulator=True)
                self.assertFalse(headers[b"x-frame-id"].startswith(b"queue-"))
                await self.check_queue("blue")
            self.assertEqual((await request("DELETE", "/api/photo-queue"))[0], 200)
            await self.check_queue(None)
            await self.queue("blue")
            self.catalogue.sync(AlbumSnapshot("fixture", "Fixture", ALBUM.photos[:1]))
            await self.check_queue(None)
            self.catalogue.sync(ALBUM)
            await self.check_queue(None)
            self.assertEqual(
                (await request("PUT", "/api/photo-queue", payload={"photo_id": "absent"}))[0],
                404,
            )

    async def test_render_failure_does_not_clear_queue(self):
        async with lifespan(app):
            await self.queue("blue")
            with patch.object(FrameService, "_ensure_render", AsyncMock(side_effect=LookupError("missing"))):
                self.assertEqual(
                    (await request("POST", "/api/device/next.raw", device=True))[0],
                    404,
                )
            await self.check_queue("blue")

    async def test_automatic_plan_matches_device_refresh_and_waits_for_confirmation(self):
        async with lifespan(app):
            first_state = await self.slideshow()
            first = first_state["next_photo_id"]
            self.assertEqual(first_state, {
                "current_photo_id": None, "next_photo_id": first, "next_mode": "automatic",
            })
            code, _, png = await self.slide_image("next", first)
            self.assertEqual((code, png), (200, b"fixture-png"))
            self.assertEqual((await self.slide_image("current", first))[0], 404)
            code, hs, raw = await request("GET", "/api/device/current.raw", device=True)
            self.assertEqual((code, raw), (200, first.encode()))
            delivery = hs[b"x-frame-id"].decode()
            self.assertTrue(delivery.startswith("auto-"))
            await self.report(delivery, status="error")
            self.assertEqual(await self.slideshow(), first_state)
            self.assertEqual(self.catalogue.get_photo(first).shown_count, 0)

        async with lifespan(app):
            self.assertEqual(await self.slideshow(), first_state)
            _, retry, _ = await request("POST", "/api/device/next.raw", device=True)
            self.assertEqual(retry[b"x-frame-id"].decode(), delivery)
            await self.report(delivery)
            await self.report(delivery, status="sleeping")
            next_state = await self.slideshow()
            following = next_state["next_photo_id"]
            self.assertEqual(next_state["current_photo_id"], first)
            self.assertNotEqual(following, first)
            self.assertEqual((await self.slide_image("current", first))[0], 200)
            self.assertEqual((await self.slide_image("next", first))[0], 404)
            _, hs, raw = await request("GET", "/api/device/current.raw", device=True)
            self.assertEqual((hs[b"x-frame-id"], raw), (first.encode(), first.encode()))
            _, next_headers, raw = await request("POST", "/api/device/next.raw", device=True)
            self.assertEqual(raw, following.encode())
            self.assertEqual(await self.slideshow(), next_state)
            await self.report(next_headers[b"x-frame-id"].decode())
            await self.report(delivery)  # Duplicate acknowledgements cannot roll back Now.
            self.assertEqual((await self.slideshow())["current_photo_id"], following)
            self.assertEqual(self.catalogue.get_photo(first).shown_count, 1)

    async def test_browsing_and_simulation_do_not_change_real_plan_or_history(self):
        async with lifespan(app):
            before = await self.slideshow()
            for mode in ("next", "random", "previous"):
                self.assertEqual((await request("POST", f"/api/frame/{mode}"))[0], 200)
                self.assertEqual((await request("GET", "/api/preview.png"))[0], 200)
            real_delivery = (await request("POST", "/api/device/next.raw", device=True))[1][b"x-frame-id"].decode()
            _, hs, _ = await request("POST", "/api/device/next.raw", device=True, simulator=True)
            self.assertFalse(hs[b"x-frame-id"].startswith(b"auto-"))
            await self.report(real_delivery, device_id="browser-simulator")
            self.assertEqual((await request("POST", "/api/device/report", device=True, simulator=True,
                payload={"device_id": "simulated-frame", "status": "displayed", "frame_id": real_delivery}))[0], 200)
            self.assertEqual(await self.slideshow(), before)
            self.assertEqual(self.catalogue.status()["new_photo_count"], 2)
            self.assertEqual((await request("GET", "/api/frame-status"))[2]["devices"], [])

    async def test_manual_override_preserves_automatic_plan_and_skips_removed_candidates(self):
        extra = AlbumSnapshot("fixture", "Fixture", (*ALBUM.photos, SourcePhoto(
            "green", "https://lh3.googleusercontent.com/green"
        )))
        self.catalogue.sync(extra)
        async with lifespan(app):
            auto = (await self.slideshow())["next_photo_id"]
            manual = next(photo.id for photo in extra.photos if photo.id != auto)
            await self.queue(manual)
            state = await self.slideshow()
            self.assertEqual((state["next_mode"], state["next_photo_id"]), ("manual", manual))
            _, mh, _ = await request("GET", "/api/device/current.raw", device=True)
            await request("DELETE", "/api/photo-queue")
            self.assertEqual((await self.slideshow())["next_photo_id"], auto)
            await self.report(mh[b"x-frame-id"].decode())  # A canceled download can still finish on the frame.
            self.assertEqual((await self.slideshow())["current_photo_id"], manual)
            self.assertEqual((await self.slideshow())["next_photo_id"], auto)
            self.catalogue.sync(AlbumSnapshot("fixture", "Fixture", tuple(
                photo for photo in extra.photos if photo.id != auto
            )))
            result = await self.slideshow()
            self.assertNotIn(result["next_photo_id"], (auto, manual, None))
            self.assertEqual(result["next_mode"], "automatic")

    async def test_no_album_and_single_photo(self):
        self.catalogue.sync(AlbumSnapshot("empty", "Empty", ()))
        async with lifespan(app):
            self.assertIsNone((await self.slideshow())["next_photo_id"])
            self.assertEqual((await request("POST", "/api/device/next.raw", device=True))[0], 404)
            self.catalogue.sync(AlbumSnapshot("single", "Single", ALBUM.photos[:1]))
            _, hs, _ = await request("POST", "/api/device/next.raw", device=True)
            await self.report(hs[b"x-frame-id"].decode())
            self.assertEqual(await self.slideshow(), {
                "current_photo_id": "red", "next_photo_id": "red", "next_mode": "automatic",
            })

    async def test_upgrade_recovers_known_report_but_not_a_legacy_preview_or_simulator(self):
        self.catalogue.set_state("current_photo_id", "blue")  # A legacy preview, not display proof.
        with sqlite3.connect(self.catalogue.path) as db:
            db.execute("INSERT INTO devices(id,status,frame_id,last_seen_at) VALUES ('browser-simulator','displayed','blue',100)")
            db.execute("INSERT INTO devices(id,status,frame_id,last_seen_at) VALUES ('ee04','sleeping','blue',99)")
        async with lifespan(app):
            self.assertIsNone((await self.slideshow())["current_photo_id"])
        with sqlite3.connect(self.catalogue.path) as db:
            db.execute("UPDATE devices SET status='displayed',frame_id='red' WHERE id='ee04'")
        async with lifespan(app):
            self.assertEqual(await self.slideshow(), {
                "current_photo_id": "red", "next_photo_id": "blue", "next_mode": "automatic",
            })

    async def test_manual_crop_retains_zoom_and_does_not_move_the_queue(self):
        async with lifespan(app):
            await self.queue("blue")
            _, preview_headers, _ = await request("GET", "/api/preview.png")
            photo_id = preview_headers[b"x-frame-id"].decode()
            payload = {"photo_id": photo_id, "x": .25, "y": .75, "crop_scale": .42}
            self.assertEqual((await request("POST", "/api/frame/focus", payload=payload))[0], 200)
            await self.check_queue("blue")
            _, hs, _ = await request("GET", "/api/preview.png")
            self.assertEqual(json.loads(hs[b"x-frame-focus"]), [.25, .75])
            self.assertEqual(float(hs[b"x-frame-crop-scale"]), .42)
            self.assertEqual(self.catalogue.get_framing(photo_id), (.25, .75, .42))
            for invalid in (0, .19, 100.01):
                self.assertEqual((await request("POST", "/api/frame/focus", payload={
                    **payload, "crop_scale": invalid,
                }))[0], 422)
            self.assertEqual(self.catalogue.get_framing(photo_id), (.25, .75, .42))
            self.assertEqual((await request("POST", "/api/frame/focus", payload={
                **payload, "x": .5, "y": .5, "crop_scale": 2.5,
            }))[0], 200)
            self.assertEqual(self.catalogue.get_framing(photo_id), (.5, .5, 2.5))
            _, hs, _ = await request("GET", "/api/preview.png")
            self.assertEqual(float(hs[b"x-frame-crop-scale"]), 2.5)
            self.assertEqual((await request("DELETE", f"/api/frame/focus?photo_id={photo_id}"))[0], 200)
            self.assertIsNone(self.catalogue.get_framing(photo_id))
            await self.check_queue("blue")

    async def test_crop_source_respects_preview_and_has_no_exif_or_browser_cache(self):
        async with lifespan(app):
            _, headers, _ = await request("GET", "/api/preview.png")
            photo_id = headers[b"x-frame-id"].decode()
            source = self.folder / "cache" / "original" / f"{FrameService._cache_key(photo_id)}.image"
            fixture = Image.new("RGB", (1600, 800), "yellow")
            exif = fixture.getexif()
            exif[274] = 6  # Rotate clockwise; full image is now 800 × 1600.
            exif[315] = "private metadata"
            fixture.save(source, format="JPEG", exif=exif)
            code, hs, data = await request("GET", f"/api/frame/crop-source.jpg?photo_id={photo_id}")
            self.assertEqual(code, 200)
            self.assertEqual(hs[b"cache-control"], b"private, no-store")
            self.assertEqual(hs[b"x-frame-source-size"], b"800,1600")
            with Image.open(BytesIO(data)) as processed:
                self.assertEqual(processed.size, (600, 1200))
                self.assertFalse(processed.getexif())
            await request("POST", "/api/frame/next")
            code, _, _ = await request("GET", f"/api/frame/crop-source.jpg?photo_id={photo_id}")
            self.assertEqual(code, 404)

    async def test_focus_changes_only_the_photo_identified_in_the_preview(self):
        async with lifespan(app):
            _, hs, _ = await request("GET", "/api/preview.png")
            photo_id = hs[b"x-frame-id"].decode()
            request_body = {"x": .3, "y": .6, "photo_id": photo_id}
            self.assertEqual((await request("POST", "/api/frame/focus", payload=request_body))[0], 200)
            self.assertEqual(self.catalogue.get_focus(photo_id), (.3, .6))
            await request("POST", "/api/frame/next")
            self.assertEqual((await request("POST", "/api/frame/focus", payload=request_body))[0], 422)
            self.assertEqual((await request("DELETE", f"/api/frame/focus?photo_id={photo_id}"))[0], 404)
            self.assertEqual(self.catalogue.get_focus(photo_id), (.3, .6))
