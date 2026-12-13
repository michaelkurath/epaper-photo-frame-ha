from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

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
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "query_string": b"",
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
