from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image

from frame_app.config import Settings
from frame_app.image_pipeline import ImagePipeline
from frame_app.local_photos import INVITE_KEY, local_base_url
from frame_app.main import family_upload, local_photo_delete, local_photo_upload
from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.service import FrameService
from frame_app.storage import Catalogue


def image_bytes():
    output = BytesIO()
    image = Image.new("RGB", (800, 480), "red")
    exif = Image.Exif()
    exif[0x010E] = "private metadata"
    image.save(output, "JPEG", exif=exif)
    return output.getvalue()


def request(*chunks):
    async def stream():
        for chunk in chunks:
            yield chunk
    return SimpleNamespace(stream=stream)


class LocalPhotoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        settings = Settings(album_url="", api_token="fixture-device-not-a-secret", data_dir=self.folder,
                            display_model="spectra_7_3_ee04", orientation="landscape")
        self.db = Catalogue(self.folder / "catalogue.sqlite3")
        self.service = FrameService(settings, None, self.db, ImagePipeline(settings.dimensions))

    async def test_mixed_albums_render_and_delete_without_touching_cloud(self):
        info = await local_photo_upload(request(image_bytes()), self.service)
        pid = info["id"]
        self.db.sync(AlbumSnapshot("google", "Cloud",
                                   (SourcePhoto("cloud", "https://lh3.googleusercontent.com/cloud"),)))
        self.assertEqual(self.service.status()["photo_count"], 2)
        self.assertIsNotNone(self.db.get_photo(pid, active_only=True))
        self.db.queue_photo(pid)
        _, raw = await self.service.device_frame(advance=True, raw=True, simulator=False)
        self.assertEqual(raw.stat().st_size, 192000)
        orig, _, _ = self.service._paths(pid)
        with Image.open(orig) as image:
            self.assertEqual(image.size, (800, 480))
            self.assertNotIn(0x010E, image.getexif())
        with self.assertRaises(HTTPException) as rejected:
            await local_photo_delete("cloud", self.service)
        self.assertEqual(rejected.exception.status_code, 404)
        result = await local_photo_delete(pid, self.service)
        self.assertEqual(result["used_bytes"], 0)
        self.assertEqual(self.db.queue_order(), [])
        self.assertFalse(orig.exists())
        self.assertFalse(raw.exists())
        self.assertIsNotNone(self.db.get_photo("cloud", active_only=True))

    async def test_border_colour_updates_cached_preview_and_actual_device_raw(self):
        photo = BytesIO()
        Image.new("RGB", (300, 600), (128, 194, 232)).save(photo, "JPEG")
        pid = (await local_photo_upload(request(photo.getvalue()), self.service))["id"]
        await self.service.set_display_options("landscape", "contain", 15, 50, "white")
        await self.service.select_preview(pid)
        self.db.queue_photo(pid)
        _, white_raw = await self.service.device_frame(advance=True, raw=True, simulator=False)
        _, white_png, _ = await self.service.preview_frame()
        await self.service.set_display_options("landscape", "contain", 15, 50, "auto")
        _, auto_png, _ = await self.service.preview_frame()
        _, auto_raw = await self.service.device_frame(advance=False, raw=True, simulator=False)
        self.assertNotEqual(white_raw, auto_raw)
        self.assertNotEqual(white_png, auto_png)
        for png, raw, ink in ((white_png, white_raw, 0), (auto_png, auto_raw, 4)):
            with Image.open(png) as image:
                packed = raw.read_bytes()
                self.assertEqual(bytes(v for b in packed for v in (b >> 4, b & 15)), image.tobytes())
                self.assertEqual(set(image.crop((0, 0, 280, 480)).tobytes()), {ink})
                self.assertEqual(set(image.crop((520, 0, 800, 480)).tobytes()), {ink})
        self.assertTrue(self.service._paths(pid)[0].exists())

    async def test_restart_cleans_interrupted_managed_files_but_not_unknown_data(self):
        info = await local_photo_upload(request(image_bytes()), self.service)
        orphan_id = "local-" + "e" * 32
        orphan = self.service.local_dir / f"{orphan_id}.jpg"
        partial = self.service.local_dir / f"{orphan_id}.tmp"
        orphan.write_bytes(b"aborted")
        partial.write_bytes(b"aborted")
        unrelated = self.service.local_dir / "keep.jpg"
        unrelated.write_bytes(b"unrelated")
        self.service._paths(info["id"])[0].unlink()
        restarted = FrameService(self.service.settings, None, self.db, self.service.pipeline)
        self.assertEqual(restarted.local_photo_status()["photos"], [])
        self.assertFalse(orphan.exists())
        self.assertFalse(partial.exists())
        self.assertTrue(unrelated.exists())

    async def test_new_local_upload_is_not_ordered_behind_old_cloud_timestamps(self):
        info = await local_photo_upload(request(image_bytes()), self.service)
        older = info["created_at"] - 3600
        self.db.sync(AlbumSnapshot("google", "Cloud", (
            SourcePhoto("google", "https://lh3.googleusercontent.com/old", created_at=older * 1000000),
        )))
        self.db.sync_albums({2: AlbumSnapshot("icloud", "Cloud", (
            SourcePhoto("icloud", "https://cvws.icloud-content.com/old", created_at=older * 1000),
        ))}, set())
        self.assertEqual(self.db.choose_next().id, info["id"])
        self.assertEqual(self.db.preview_photo().id, info["id"])
        self.assertEqual(self.db.browse_photo(None, "next").id, info["id"])

    async def test_invalid_and_quota_uploads_preserve_disk(self):
        with self.assertRaises(HTTPException) as malformed:
            await local_photo_upload(request(b"not an image"), self.service)
        self.assertEqual(malformed.exception.status_code, 422)
        self.service.set_local_limit(1)
        with patch("frame_app.service.normalize_photo", return_value=(b"x" * 1048577, 1, 1)):
            with self.assertRaises(HTTPException) as quota:
                await local_photo_upload(request(b"x"), self.service)
        self.assertEqual(quota.exception.status_code, 507)
        self.assertEqual(list(self.service.local_dir.iterdir()), [])
        self.assertEqual(self.service.local_photo_status()["used_bytes"], 0)

    async def test_family_invite_is_hashed_scoped_and_revocable(self):
        with self.assertRaises(HTTPException) as no_invite:
            await family_upload(request(b""), None, self.service)
        self.assertEqual(no_invite.exception.status_code, 401)
        with patch.dict("sys.modules", {
            "frame_app.local_qr": SimpleNamespace(qr_data_url=lambda url: "data:image/png;base64,fixture")
        }):
            link = self.service.create_local_invite("http://homeassistant.local:8080")["url"]
        token = link.split("#token=")[1]
        self.assertNotEqual(token, self.db.get_state(INVITE_KEY))
        self.assertNotIn(token, repr(self.service.local_photo_status()))
        album = await family_upload(request(image_bytes()), "Bearer " + token, self.service)
        self.assertGreater(album["bytes"], 0)
        self.db.set_state(INVITE_KEY, "")
        with self.assertRaises(HTTPException) as revoked:
            await family_upload(request(b""), "Bearer " + token, self.service)
        self.assertEqual(revoked.exception.status_code, 401)

    def test_qr_address_stays_local(self):
        for url in ["https://example.com", "https://127.0.0.1", "https://192.168.0.8/a",
                    "https://x.local@attacker.example", "https://homeassistant.local?bad=1"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                local_base_url(url)
        self.assertEqual(local_base_url("http://192.168.0.8:8080/"), "http://192.168.0.8:8080")
