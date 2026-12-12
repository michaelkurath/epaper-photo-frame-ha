from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from frame_app.config import Settings
from frame_app.main import SCHEDULE_STATE_KEY, app, lifespan
from frame_app.service import FrameService
from frame_app.storage import Catalogue


DEFAULT = {"frame_interval_hours": 4, "night_start": "23:00", "night_end": "07:00"}
CUSTOM = {"frame_interval_hours": 2, "night_start": "21:45", "night_end": "06:30"}
TEST_TOKEN = "fixture-device-token"


async def call(method, path, payload=None, *, token=None):
    headers = []
    if payload is not None:
        headers.append((b"content-type", b"application/json"))
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "query_string": b"",
        "headers": headers, "server": ("testserver", 80),
    }
    events = []

    async def receive():
        return {
            "type": "http.request",
            "body": json.dumps(payload).encode() if payload is not None else b"",
            "more_body": False,
        }

    async def send(event):
        events.append(event)

    await app(scope, receive, send)
    body = b"".join(event.get("body", b"") for event in events)
    return events[0]["status"], json.loads(body)


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = Settings(
            album_url="https://photos.google.com/share/fixture?key=test",
            api_token=TEST_TOKEN,
            data_dir=Path(temporary.name),
            display_model="spectra_7_3_ee04",
            orientation="landscape",
        )
        patcher = patch.object(Settings, "load", return_value=self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(FrameService, "background_sync", lambda _: asyncio.Event().wait())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def check_schedule(self, values, override):
        self.assertEqual(
            await call("GET", "/api/schedule"),
            (200, {**values, "uses_dashboard_settings": override}),
        )

    async def test_schedule_survives_restart_and_updates_existing_device_api(self):
        async with lifespan(app):
            await self.check_schedule(DEFAULT, False)
            code, data = await call("PUT", "/api/schedule", CUSTOM)
            self.assertEqual((code, data), (200, {**CUSTOM, "uses_dashboard_settings": True}))
            self.assertEqual((await call("GET", "/api/device/config"))[0], 401)
            code, data = await call("GET", "/api/device/config", token=TEST_TOKEN)
            self.assertEqual(code, 200)
            self.assertEqual(data["frame_interval_seconds"], 7200)
            self.assertEqual(data["night_start"], CUSTOM["night_start"])
            self.assertEqual(data["night_end"], CUSTOM["night_end"])
            self.assertEqual((data["width"], data["height"], data["raw_size_bytes"]), (800, 480, 192000))
            self.assertEqual(data["protocol_version"], 1)

        async with lifespan(app):
            await self.check_schedule(CUSTOM, True)
            self.assertEqual(
                await call("DELETE", "/api/schedule"),
                (200, {**DEFAULT, "uses_dashboard_settings": False}),
            )
        async with lifespan(app):
            await self.check_schedule(DEFAULT, False)

    async def test_invalid_fields_do_not_replace_schedule(self):
        async with lifespan(app):
            self.assertEqual((await call("PUT", "/api/schedule", CUSTOM))[0], 200)
            for changes in (
                {"frame_interval_hours": 0},
                {"frame_interval_hours": 169},
                {"frame_interval_hours": True},
                {"frame_interval_hours": 2.5},
                {"night_start": "24:00"},
                {"night_end": "6:30"},
                {"api_token": "ignored-field"},
            ):
                with self.subTest(changes=changes):
                    self.assertEqual((await call("PUT", "/api/schedule", {**CUSTOM, **changes}))[0], 422)
                    await self.check_schedule(CUSTOM, True)

    async def test_corrupt_state_falls_back_and_equal_times_are_allowed(self):
        catalogue = Catalogue(self.settings.data_dir / "catalogue.sqlite3")
        catalogue.set_state(SCHEDULE_STATE_KEY, "{invalid")
        async with lifespan(app):
            await self.check_schedule(DEFAULT, False)
            equal = {**CUSTOM, "night_start": "00:00", "night_end": "00:00"}
            self.assertEqual((await call("PUT", "/api/schedule", equal))[0], 200)
            await self.check_schedule(equal, True)
