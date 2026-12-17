from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
from urllib.request import Request

from fastapi import HTTPException

from frame_app.config import Settings
from frame_app.image_pipeline import ImagePipeline
from frame_app.main import remove_album_link, save_album_link
from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.service import FrameService, AlbumLinkValidationError
from frame_app.sources.google_photos import (
    GooglePhotosError, GooglePhotosPublicAlbum, _RestrictedRedirects,
)
from frame_app.storage import Catalogue, FIRST_ALBUM_URL_KEY, SECOND_ALBUM_URL_KEY


FIRST = "https://photos.google.com/share/first?key=first-key"
SECOND = "https://photos.app.goo.gl/synthetic-second"
REPLACEMENT = "https://photos.google.com/share/replacement?key=never-return-this-key"


def album(name, *ids):
    return AlbumSnapshot(
        name, name.title(),
        tuple(SourcePhoto(i, f"https://lh3.googleusercontent.com/{name}/{i}") for i in ids),
    )


class SecondAlbumTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "catalogue.sqlite3"
        self.db = Catalogue(self.path)
        settings = Settings(album_url=FIRST, api_token="0123456789abcdef", data_dir=root)
        self.source = AsyncMock()
        self.service = FrameService(settings, self.source, self.db, ImagePipeline(settings.dimensions))

    async def test_initial_upgrade_preserves_identity_queue_focus_and_history(self):
        self.db.sync(album("first", "a", "shared"), now=1)
        self.db.mark_shown("a", now=2)
        self.db.set_focus("shared", .2, .7)
        queued = self.db.queue_photo("shared")
        self.assertTrue(self.db.issue_photo("shared", queued["delivery_id"], "manual"))
        # Match the 0.6.7 schema by removing only the new membership table and marker.
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE album_membership")
            db.execute("DELETE FROM state WHERE key = 'album_membership_migrated'")
        upgraded = Catalogue(self.path)
        self.assertEqual(upgraded.status()["albums"][0]["photo_count"], 2)
        self.assertEqual(upgraded.queued_photo(), queued)
        self.assertEqual(upgraded.get_focus("shared"), (.2, .7))
        self.assertEqual(upgraded.get_photo("a").shown_count, 1)
        upgraded.sync_albums({2: album("second", "shared", "b")}, set(), second_url=SECOND)
        upgraded.record_device_report(device_id="ee04", firmware_version=None, status="displayed",
                                      frame_id=queued["delivery_id"], battery_percent=None,
                                      wifi_rssi=None, cycle_ms=None, detail=None, now=3)
        restarted = Catalogue(self.path)
        self.assertIsNone(restarted.queued_photo())
        self.assertEqual(restarted.slideshow()["current_photo_id"], "shared")
        self.assertEqual(restarted.status()["photo_count"], 3)
        self.assertEqual(restarted.get_state(SECOND_ALBUM_URL_KEY), SECOND)

    async def test_add_duplicate_preserves_queue_and_combines_counts(self):
        self.db.sync(album("first", "a", "shared"))
        queued = self.db.queue_photo("a")
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("second", "b", "shared")):
            status = await self.service.save_album_link(2, SECOND)
        self.assertEqual(status["photo_count"], 3)
        self.assertEqual([a["photo_count"] for a in status["albums"]], [2, 2])
        self.assertEqual(self.db.queued_photo(), queued)
        self.assertEqual(len(self.db.photo_urls("shared")), 2)
        self.assertNotIn(SECOND, repr(status))
        self.assertNotIn("first-key", repr(status))

    async def test_failed_source_keeps_its_last_good_photos_and_queue(self):
        self.db.sync(album("first", "a", "shared"), now=1)
        self.db.sync_albums({2: album("second", "b", "shared")}, set(), second_url=SECOND, now=1)
        queued = self.db.queue_photo("shared")
        self.source.fetch.return_value = album("first", "new")
        with patch.object(GooglePhotosPublicAlbum, "fetch", side_effect=GooglePhotosError("private detail")):
            status = await self.service.sync()
        self.assertEqual(status["photo_count"], 3)
        self.assertIsNone(status["albums"][0]["error"])
        self.assertIsNotNone(status["albums"][1]["error"])
        self.assertEqual(status["albums"][1]["last_sync"], 1)
        self.assertNotIn("private detail", repr(status))
        self.assertEqual(self.db.queued_photo(), queued)
        self.assertFalse(self.db.get_photo("a", active_only=True))
        self.assertTrue(self.db.get_photo("b", active_only=True))
        self.assertTrue(self.db.get_photo("new", active_only=True))
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("second", "c", "shared")):
            recovered = await self.service.sync()
        self.assertIsNone(recovered["albums"][1]["error"])
        self.assertFalse(self.db.get_photo("b", active_only=True))
        self.assertTrue(self.db.get_photo("c", active_only=True))
        self.assertEqual(self.db.queued_photo(), queued)

    async def test_moving_photo_between_slots_in_one_sync_keeps_queue(self):
        self.db.sync(album("first", "a", "move"))
        self.db.sync_albums({2: album("second", "b")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("move")
        self.source.fetch.return_value = album("first", "a")
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("second", "b", "move")):
            await self.service.sync()
        self.assertEqual(self.db.queued_photo(), queued)
        self.assertEqual(self.db.photo_urls("move"), ("https://lh3.googleusercontent.com/second/move",))

    async def test_removal_only_deactivates_second_only_photos(self):
        self.db.sync(album("first", "a", "shared"))
        self.db.sync_albums({2: album("second", "b", "shared")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("shared")
        status = await self.service.remove_album(2)
        self.assertEqual(self.db.queued_photo(), queued)
        self.assertFalse(status["albums"][1]["configured"])
        self.assertEqual(status["photo_count"], 2)
        self.assertFalse(self.db.get_photo("b", active_only=True))
        self.assertEqual(self.db.photo_urls("shared"), ("https://lh3.googleusercontent.com/first/shared",))

    async def test_remove_first_keeps_second_shared_and_local_photos(self):
        self.db.sync_albums({1: album("first", "a", "shared"),
                             2: album("second", "b", "shared")}, set(),
                            first_url=REPLACEMENT, second_url=SECOND)
        self.db.add_local_photo("local-test", 800, 480, 100)
        self.db.queue_photo("a")
        self.db.queue_photo("shared")
        status = await remove_album_link("first", self.service)
        self.assertFalse(status["albums"][0]["configured"])
        self.assertIsNone(status["albums"][0]["title"])
        self.assertTrue(status["albums"][1]["configured"])
        self.assertEqual(self.db.get_state(SECOND_ALBUM_URL_KEY), SECOND)
        self.assertEqual(self.db.get_state(FIRST_ALBUM_URL_KEY), "")
        self.assertFalse(self.db.get_photo("a", active_only=True))
        self.assertTrue(self.db.get_photo("local-test", active_only=True))
        self.assertEqual(self.db.photo_urls("shared"),
                         ("https://lh3.googleusercontent.com/second/shared",))
        self.assertEqual(self.db.queued_photo()["photo_id"], "shared")
        status = await remove_album_link("second", self.service)
        self.assertFalse(any(slot["configured"] for slot in status["albums"]))
        self.assertEqual(status["photo_count"], 1)
        self.assertEqual(self.db.local_status()[0]["id"], "local-test")

    async def test_removing_legacy_first_survives_restart_and_allows_readding(self):
        self.db.sync(album("first", "a"))
        self.assertTrue(self.service.status()["albums"][0]["from_app_configuration"])
        await remove_album_link("first", self.service)
        reopened = Catalogue(self.path)
        app = FrameService(self.service.settings, self.source, reopened, self.service.pipeline)
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("first", "a")) as fetch:
            status = await app.sync()
            fetch.assert_not_awaited()
            self.source.fetch.assert_not_awaited()
            self.assertFalse(status["albums"][0]["configured"])
            self.assertEqual(status["photo_count"], 0)
            status = await save_album_link("first", app, {"url": FIRST})
        self.assertTrue(status["albums"][0]["configured"])
        self.assertFalse(status["albums"][0]["from_app_configuration"])
        self.assertEqual(status["photo_count"], 1)

    async def test_removed_queued_photo_still_matches_issued_hardware_ack(self):
        self.db.sync(album("first", "a"))
        self.db.sync_albums({2: album("second", "b")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("b")
        self.assertTrue(self.db.issue_photo("b", queued["delivery_id"], "manual"))
        await self.service.remove_album(2)
        self.assertIsNone(self.db.queued_photo())
        self.db.record_device_report(device_id="ee04", firmware_version=None,
                                    status="displayed", frame_id=queued["delivery_id"],
                                    battery_percent=None, wifi_rssi=None, cycle_ms=None, detail=None)
        self.assertEqual(self.db.slideshow()["current_photo_id"], "b")
        self.assertEqual(self.db.slideshow()["next_photo_id"], "a")

    async def test_invalid_or_unreadable_replacement_preserves_old_link(self):
        self.db.sync(album("first", "a"))
        self.db.sync_albums({2: album("second", "b")}, set(), second_url=SECOND)
        for url in (FIRST, "https://not-google.example/album"):
            with self.assertRaises(AlbumLinkValidationError):
                await self.service.save_album_link(2, url)
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("first", "a")):
            with self.assertRaises(AlbumLinkValidationError):
                await self.service.save_album_link(2, REPLACEMENT)
        with patch.object(GooglePhotosPublicAlbum, "fetch",
                          side_effect=GooglePhotosError(REPLACEMENT)):
            with self.assertRaises(HTTPException) as response:
                await save_album_link("second", self.service, {"url": REPLACEMENT})
        self.assertEqual(response.exception.status_code, 502)
        self.assertNotIn(REPLACEMENT, response.exception.detail)
        self.assertEqual(self.db.get_state(SECOND_ALBUM_URL_KEY), SECOND)
        self.assertTrue(self.db.get_photo("b", active_only=True))

    async def test_existing_primary_and_secondary_continue_without_reentry(self):
        self.db.sync(album("first", "a", "shared"))
        self.db.sync_albums({2: album("second", "shared", "b")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("shared")
        reopened = Catalogue(self.path)
        app = FrameService(self.service.settings, self.source, reopened, self.service.pipeline)
        status = app.status()
        self.assertTrue(status["albums"][0]["from_app_configuration"])
        self.assertTrue(status["albums"][1]["configured"])
        self.assertEqual(status["photo_count"], 3)
        self.assertEqual(reopened.queued_photo(), queued)
        self.assertNotIn(FIRST, repr(status))
        self.assertNotIn(SECOND, repr(status))

    async def test_replacing_first_preserves_second_and_survives_restart(self):
        self.db.sync(album("first", "a", "shared"))
        self.db.sync_albums({2: album("second", "shared", "b")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("shared")
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("replacement", "new")):
            status = await save_album_link("first", self.service, {"url": REPLACEMENT})
        self.assertFalse(status["albums"][0]["from_app_configuration"])
        self.assertEqual(status["albums"][0]["title"], "Replacement")
        self.assertEqual(self.db.get_state(SECOND_ALBUM_URL_KEY), SECOND)
        self.assertEqual(self.db.queued_photo(), queued)
        self.assertEqual(self.db.get_state(FIRST_ALBUM_URL_KEY), REPLACEMENT)
        self.assertNotIn(REPLACEMENT, repr(status))
        reopened = Catalogue(self.path)
        app = FrameService(self.service.settings, self.source, reopened, self.service.pipeline)

        async def fetch_owned(reader):
            return {REPLACEMENT: album("replacement", "fresh"),
                    SECOND: album("second", "shared", "b")}[reader.album_url]

        with patch.object(GooglePhotosPublicAlbum, "fetch", fetch_owned):
            updated = await app.sync()
        self.source.fetch.assert_not_awaited()
        self.assertEqual(updated["photo_count"], 3)
        self.assertTrue(reopened.get_photo("fresh", active_only=True))
        self.assertEqual(reopened.queued_photo(), queued)

    async def test_failed_primary_link_and_duplicate_leave_both_sources_intact(self):
        self.db.sync(album("first", "a"))
        self.db.sync_albums({2: album("second", "b")}, set(), second_url=SECOND)
        queued = self.db.queue_photo("a")
        with self.assertRaises(AlbumLinkValidationError):
            await self.service.save_album_link(1, SECOND)
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("second", "b")):
            with self.assertRaises(AlbumLinkValidationError):
                await self.service.save_album_link(1, REPLACEMENT)
        with patch.object(GooglePhotosPublicAlbum, "fetch", side_effect=GooglePhotosError(REPLACEMENT)):
            with self.assertRaises(HTTPException) as rejected:
                await save_album_link("first", self.service, {"url": REPLACEMENT})
        self.assertEqual(rejected.exception.status_code, 502)
        self.assertNotIn(REPLACEMENT, rejected.exception.detail)
        self.assertIsNone(self.db.get_state(FIRST_ALBUM_URL_KEY))
        self.assertEqual(self.db.get_state(SECOND_ALBUM_URL_KEY), SECOND)
        self.assertEqual(self.db.queued_photo(), queued)

    async def test_starting_without_an_album_does_not_poll_a_provider(self):
        settings = Settings(album_url="", api_token=self.service.settings.api_token,
                            data_dir=self.service.settings.data_dir)
        app = FrameService(settings, None, self.db, self.service.pipeline)
        with patch.object(GooglePhotosPublicAlbum, "fetch", return_value=album("first", "a")) as fetch:
            initial = await app.sync()
            fetch.assert_not_awaited()
            self.assertFalse(initial["albums"][0]["configured"])
            self.assertFalse(initial["albums"][1]["configured"])
            status = await app.save_album_link(1, FIRST)
        self.assertTrue(status["albums"][0]["configured"])
        self.assertNotIn(FIRST, repr(status))

    async def test_overlap_has_an_independent_image_download_fallback(self):
        self.db.sync(album("first", "shared"))
        self.db.sync_albums({2: album("second", "shared")}, set(), second_url=SECOND)
        photo = self.db.get_photo("shared")
        dest = self.path.with_name("asset")
        with patch.object(self.service, "_download_sync", side_effect=(OSError(), None)) as fetch:
            await self.service._download(photo, dest)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [
            "https://lh3.googleusercontent.com/first/shared",
            "https://lh3.googleusercontent.com/second/shared",
        ])


class AlbumReadTests(unittest.TestCase):
    def test_incomplete_and_unproven_empty_photos_never_get_snapshotted(self):
        reader = GooglePhotosPublicAlbum(FIRST)
        html = f'<link rel="canonical" href="{FIRST}">'.encode()
        good = ["x", ["https://lh3.googleusercontent.com/x", 800, 480]]
        with patch.object(reader, "_open", side_effect=lambda *args, **kw: BytesIO(html)):
            with patch.object(reader, "_rpc_page", return_value=[None, [good], None, ["x", "Title"]]):
                self.assertEqual(len(reader._fetch_sync().photos), 1)
            for payload in ([None, []], [None, [], None], [None, [good, None], None]):
                with self.subTest(payload=payload), patch.object(reader, "_rpc_page", return_value=payload):
                    with self.assertRaises(GooglePhotosError):
                        reader._fetch_sync()
            with patch.object(reader, "_rpc_page", return_value=[None, [good], "repeat"]):
                with self.assertRaises(GooglePhotosError):
                    reader._fetch_sync()

    def test_short_share_redirect_stays_within_google_photos_hosts(self):
        handler = _RestrictedRedirects(GooglePhotosPublicAlbum.is_share_url)
        request = Request(SECOND)
        self.assertEqual(handler.redirect_request(request, None, 302, "", {}, FIRST).full_url, FIRST)
        for target in ("http://photos.google.com/share/example",
                       "https://photos.google.com.example.net/a",
                       "https://photos.google.com:8443/a"):
            with self.subTest(target=target), self.assertRaises(GooglePhotosError):
                handler.redirect_request(request, None, 302, "", {}, target)
