from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from frame_app.config import Settings
from frame_app.main import app, lifespan
from frame_app.service import FrameService
from frame_app.storage import Catalogue
from test_schedule import TEST_TOKEN, call


def report(catalogue: Catalogue, status: str, now: int, detail: str | None = None) -> None:
    catalogue.record_device_report(
        device_id="ee04-example", firmware_version="0.2.1-ha", status=status,
        frame_id="photo-1", battery_percent=None, wifi_rssi=-53, cycle_ms=None,
        detail=detail, now=now, wake_interval_seconds=14400,
    )


class FrameStatusStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "catalogue.sqlite3"

    def test_sleep_and_errors_do_not_erase_the_last_successful_refresh(self):
        catalogue = Catalogue(self.database)
        report(catalogue, "displayed", 100)
        report(catalogue, "sleeping", 105, "timer")
        [device] = Catalogue(self.database).devices()
        self.assertEqual(device["last_displayed_at"], 100)
        self.assertEqual(device["last_seen_at"], 105)
        self.assertEqual(device["estimated_wake_at"], 14505)
        report(catalogue, "error", 14506, "Wi-Fi reconnect failed")
        report(catalogue, "sleeping", 14507, "night window")
        [device] = catalogue.devices()
        self.assertEqual(device["last_displayed_at"], 100)
        self.assertEqual(device["last_error_at"], 14506)
        self.assertEqual(device["last_error_detail"], "Wi-Fi reconnect failed")
        self.assertIsNone(device["estimated_wake_at"])
        report(catalogue, "displayed", 14600)
        [device] = catalogue.devices()
        self.assertEqual(device["last_displayed_at"], 14600)
        self.assertIsNone(device["last_error_at"])
        self.assertIsNone(device["last_error_detail"])

    def test_migration_preserves_legacy_telemetry_without_inventing_refreshes(self):
        with sqlite3.connect(self.database) as db:
            db.executescript("""
                CREATE TABLE devices (
                    id TEXT PRIMARY KEY,
                    firmware_version TEXT,
                    status TEXT NOT NULL,
                    frame_id TEXT,
                    battery_percent INTEGER,
                    wifi_rssi INTEGER,
                    cycle_ms INTEGER,
                    detail TEXT,
                    last_seen_at INTEGER NOT NULL
                );
                INSERT INTO devices(id, status, frame_id, last_seen_at)
                    VALUES ('old-display', 'displayed', 'a', 100),
                           ('old-sleep', 'sleeping', 'b', 200);
                INSERT INTO devices(id, status, detail, last_seen_at)
                    VALUES ('old-error', 'error', 'panel busy', 300);
            """)
        for _ in range(2):
            devices = {device["device_id"]: device for device in Catalogue(self.database).devices()}
            self.assertEqual(devices["old-display"]["last_displayed_at"], 100)
            self.assertEqual(devices["old-sleep"]["last_seen_at"], 200)
            self.assertIsNone(devices["old-sleep"]["last_displayed_at"])
            self.assertIsNone(devices["old-sleep"]["estimated_wake_at"])
            self.assertEqual(devices["old-error"]["last_error_at"], 300)
            self.assertEqual(devices["old-error"]["last_error_detail"], "panel busy")


class FrameStatusApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_reports_appear_and_simulator_is_excluded(self):
        with TemporaryDirectory() as temp:
            settings = Settings(
                album_url="https://photos.google.com/share/fixture?key=test",
                api_token=TEST_TOKEN, data_dir=Path(temp), frame_interval_hours=2,
            )
            with patch.object(Settings, "load", return_value=settings), patch.object(
                FrameService, "background_sync", lambda _: asyncio.Event().wait()
            ):
                async with lifespan(app):
                    code, status = await call("GET", "/api/frame-status")
                    self.assertEqual((code, status["devices"]), (200, []))
                    for device_id in ("browser-simulator", "ee04-example"):
                        payload = {"device_id": device_id, "status": "displayed", "frame_id": "photo-1"}
                        self.assertEqual((await call("POST", "/api/device/report", payload))[0], 401)
                        self.assertEqual((await call("POST", "/api/device/report", payload, token=TEST_TOKEN))[0], 200)
                    code, _ = await call("POST", "/api/device/report", {
                        "device_id": "ee04-example", "status": "sleeping", "detail": "timer",
                    }, token=TEST_TOKEN)
                    self.assertEqual(code, 200)
                    _, status = await call("GET", "/api/frame-status")
                    [device] = status["devices"]
                    self.assertEqual(device["device_id"], "ee04-example")
                    self.assertIsNotNone(device["last_displayed_at"])
                    self.assertEqual(device["estimated_wake_at"] - device["last_seen_at"], 7200)
                    self.assertNotIn(TEST_TOKEN, str(status))
