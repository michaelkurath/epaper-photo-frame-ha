from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from fastapi import HTTPException

from frame_app.config import Settings
from frame_app.image_pipeline import ImagePipeline
from frame_app.main import save_album_link
from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.service import AlbumLinkValidationError, FrameService
from frame_app.sources.google_photos import GooglePhotosPublicAlbum
from frame_app.sources.icloud import ICloudPhotosError, ICloudPublicAlbum, _OnlyAppleImages
from frame_app.storage import Catalogue, FIRST_ALBUM_URL_KEY, SECOND_ALBUM_URL_KEY


APPLE = "https://www.icloud.com/sharedalbum/#testAlbum123"
GOOGLE = "https://photos.google.com/share/example?key=fixture"
SIGNED = "https://cvws.icloud-content.com/S/picture?token=synthetic"


def photo(guid):
    return {"photoGuid": guid, "derivatives": {
        "320": {"width": "320", "height": "240", "checksum": guid + "-small"},
        "1024": {"width": "1024", "height": "768", "checksum": guid + "-big"},
    }}


def assets(*guids):
    host = "cvws.icloud-content.com"
    return {"items": {g + "-big": {"url_location": host, "url_path": "/S/" + g}
                      for g in guids},
            "locations": {host: {"scheme": "https", "hosts": [host]}}}


def icloud(*ids, url=SIGNED):
    return AlbumSnapshot("icloud:testAlbum123", "Apple", tuple(
        SourcePhoto("icloud:" + i, url) for i in ids))


class AppleStreamTests(unittest.TestCase):
    def test_supports_album_links_but_not_invitations_or_unapproved_hosts(self):
        for url in (APPLE, APPLE + ";PHOTO-GUID", APPLE.replace("www.icloud.com", "icloud.com")):
            self.assertEqual(ICloudPublicAlbum(url).token, "testAlbum123")
        for url in (
            APPLE.replace("https:", "http:"), APPLE.replace("icloud.com", "icloud.com.example.org"),
            APPLE.replace("www.icloud.com", "www.icloud.com:8443"),
            APPLE.replace("www.icloud.com", "user@www.icloud.com"),
            APPLE.replace("/sharedalbum", "/photos"), APPLE + "#again",
            APPLE.replace("testAlbum123", "several/segments"),
        ):
            with self.subTest(url=url):
                self.assertFalse(ICloudPublicAlbum.is_share_url(url))

    def test_photo_list_and_exact_derivative_mapping_and_batching(self):
        reader = ICloudPublicAlbum(APPLE)
        ids = [f"photo-{i}" for i in range(101)]
        def respond(operation, payload):
            if operation == "webstream":
                self.assertEqual(payload, {"streamCtag": None})
                return {"streamName": "Sample", "photos": [photo(i) for i in ids] + [
                    {"photoGuid": "v", "mediaAssetType": "video"}]}
            self.assertEqual(operation, "webasseturls")
            self.assertLessEqual(len(payload["photoGuids"]), 100)
            return assets(*payload["photoGuids"])
        with patch.object(reader, "_post", side_effect=respond) as post:
            snapshot = reader._fetch_sync()
        self.assertEqual(post.call_count, 3)
        self.assertEqual(snapshot.title, "Sample")
        self.assertEqual(snapshot.photos[-1], SourcePhoto("icloud:photo-100",
                        "https://cvws.icloud-content.com/S/photo-100", 1024, 768))

    def test_missing_match_and_disallowed_cdn_do_not_change_snapshot(self):
        reader = ICloudPublicAlbum(APPLE)
        for response in (assets("wrong"), {"items": {
            "id-big": {"url_path": "https://unrelated.example/p.jpg"},
            "id-small": {"url_location": "cvws.icloud-content.com", "url_path": "//unrelated.example/p.jpg"},
        }}):
            with self.subTest(response=response), patch.object(reader, "_post",
                    side_effect=[{"photos": [photo("id")]}, response]):
                with self.assertRaises(ICloudPhotosError):
                    reader._fetch_sync()

    def test_partition_routing_accepts_only_apple_and_no_loop(self):
        reader = ICloudPublicAlbum(APPLE)
        def redirect(host):
            return HTTPError("https://example", 330, "Shard routing", {},
                             BytesIO(json.dumps({"X-Apple-MMe-Host": host}).encode()))
        def response(payload):
            data = BytesIO(json.dumps(payload).encode())
            data.headers = {}
            return data
        with patch.object(reader, "_open", side_effect=[redirect("p37-sharedstreams.icloud.com"),
                                                          response({"photos": []})]) as transport:
            self.assertEqual(reader._post("webstream", {}), {"photos": []})
            self.assertEqual(transport.call_args.args[0].host, "p37-sharedstreams.icloud.com")
        for host in ("p37-sharedstreams.icloud.com", "p37-sharedstreams.icloud.com.other.net"):
            with patch.object(reader, "_open", side_effect=redirect(host)) as transport:
                with self.assertRaises(ICloudPhotosError):
                    reader._post("webstream", {})
                self.assertEqual(transport.call_count, 1)

    def test_signed_urls_unchanged_and_redirect_stays_on_apple(self):
        self.assertEqual(FrameService._download_url(SIGNED), SIGNED)
        handler = _OnlyAppleImages()
        with self.assertRaises(ICloudPhotosError):
            handler.redirect_request(Request(SIGNED), None, 302, "", {},
                                     "https://icloud-content.com.other.net/photo")


class MixedAlbumTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "catalogue.sqlite3"
        self.settings = Settings(album_url="", api_token="fixture-only-not-a-secret",
                                 data_dir=self.path.parent)
        self.service = self.reopened()

    def reopened(self):
        return FrameService(self.settings, None, Catalogue(self.path),
                            ImagePipeline(self.settings.dimensions))

    async def test_both_slots_can_select_either_provider_and_keep_local_state(self):
        google = AlbumSnapshot("google", "Google", (
            SourcePhoto("one", "https://lh3.googleusercontent.com/photo"),))
        for apple_slot, google_slot in (("first", "second"), ("second", "first")):
            with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one")), \
                    patch.object(GooglePhotosPublicAlbum, "fetch", return_value=google):
                first = await save_album_link(apple_slot, self.service, {"url": APPLE})
                self.assertNotIn(APPLE, repr(first))
                both = await save_album_link(google_slot, self.service, {"url": GOOGLE})
                self.assertEqual(both["photo_count"], 2)
                self.assertTrue(self.service.catalogue.get_photo("icloud:one", active_only=True))
            with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one", "two")), \
                    patch.object(GooglePhotosPublicAlbum, "fetch", return_value=google):
                reopened = self.reopened()
                self.assertEqual((await reopened.sync())["photo_count"], 3)
                self.assertTrue(reopened.catalogue.get_photo("icloud:two", active_only=True))
            # Start the opposite direction from fresh slots; removal never touches Apple/Google.
            await self.service.remove_second_album()
            self.service.catalogue.set_state(FIRST_ALBUM_URL_KEY, "")
            self.service.catalogue.sync_albums({1: google}, set())

    async def test_unreadable_link_and_duplicate_keep_prior_link_and_queue(self):
        with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one")):
            await self.service.save_album_link(2, APPLE)
            with self.assertRaises(AlbumLinkValidationError):
                await self.service.save_album_link(1, APPLE + ";other-photo")
        queued = self.service.catalogue.queue_photo("icloud:one")
        replacement = APPLE.replace("123", "321")
        with patch.object(ICloudPublicAlbum, "fetch", side_effect=ICloudPhotosError(replacement)):
            with self.assertRaises(HTTPException) as blocked:
                await save_album_link("second", self.service, {"url": replacement})
        self.assertEqual(blocked.exception.status_code, 502)
        self.assertNotIn(replacement, blocked.exception.detail)
        self.assertEqual(self.service.catalogue.get_state(SECOND_ALBUM_URL_KEY), APPLE)
        self.assertEqual(self.service.catalogue.queued_photo(), queued)

    async def test_expired_image_url_is_refreshed_and_retried_once(self):
        new_url = SIGNED.replace("synthetic", "fresh")
        with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one")):
            await self.service.save_album_link(1, APPLE)
        photo = self.service.catalogue.get_photo("icloud:one")
        with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one", url=new_url)), \
                patch.object(self.service, "_download_sync",
                             side_effect=(HTTPError(SIGNED, 403, "", {}, None), None)) as downloader:
            await self.service._download(photo, self.path.with_suffix(".img"))
        self.assertEqual([call.args[0] for call in downloader.call_args_list], [SIGNED, new_url])


class CloudKitTests(unittest.TestCase):
    LINK = "https://photos.icloud.com/shared/album/synthetic_cloudkit_key_123"
    ZONE = {"zoneName": "SharedPhotos", "ownerRecordName": "fixture"}
    PARTITION = "https://p37-ckdatabasews.icloud.com"
    TOKEN = "fixture-anonymous-token"

    @classmethod
    def resolve(cls):
        return {"results": [{"zoneID": cls.ZONE, "anonymousPublicAccess": {
            "token": cls.TOKEN, "databasePartition": cls.PARTITION,
        }}]}

    @staticmethod
    def sample():
        return [
            {"recordName": "fixture-asset", "recordType": "CPLAsset", "fields": {
                "masterRef": {"value": {"recordName": "fixture-master"}},
                "assetDate": {"value": 1797480000000},
            }},
            {"recordName": "fixture-master", "recordType": "CPLMaster", "fields": {
                "itemType": {"value": "public.jpeg"},
                "resJPEGMedRes": {"value": {"downloadURL": SIGNED + "&file=${f}"}},
            }},
        ]

    def test_modern_public_link_follows_anonymous_apple_partition_and_queries_photos(self):
        from frame_app.service import public_album_source
        reader = public_album_source(self.LINK)
        with patch.object(reader, "_post", side_effect=[self.resolve(),
                {"records": self.sample()}, {"records": []}]) as transport:
            snapshot = reader._fetch_sync()
        self.assertEqual(snapshot.photos, (SourcePhoto("icloud:ck:fixture-asset",
                         SIGNED + "&file=public.jpeg", created_at=1797480000000),))
        self.assertIn("ckdatabasews.icloud.com/", transport.call_args_list[0].args[0])
        query = transport.call_args_list[1].args[0]
        self.assertTrue(query.startswith(self.PARTITION + "/"))
        self.assertIn("publicAccessAuthToken=" + self.TOKEN, query)
        self.assertEqual(transport.call_args_list[2].args[1]["query"]["filterBy"][0]["fieldValue"]["value"], 1)

    def test_cloudkit_fallback_reads_complete_zone(self):
        from frame_app.service import public_album_source
        reader = public_album_source(self.LINK)
        a, m = self.sample()
        with patch.object(reader, "_post", side_effect=[self.resolve(), {"serverErrorCode": "BAD_REQUEST"},
                {"zones": [{"records": [a], "moreComing": True, "syncToken": "next-page"}]},
                {"zones": [{"records": [m], "moreComing": False}]}]) as transport:
            self.assertEqual(len(reader._fetch_sync().photos), 1)
        self.assertEqual(transport.call_args_list[-1].args[1]["zones"][0]["syncToken"], "next-page")

    def test_cloudkit_never_sends_token_to_other_hosts_or_reads_private_albums(self):
        from frame_app.service import public_album_source
        reader = public_album_source(self.LINK)
        for bad in ({"results": [{"zoneID": self.ZONE}]},
                    {"results": [{"zoneID": self.ZONE, "anonymousPublicAccess": {
                        "token": self.TOKEN, "databasePartition": self.PARTITION + ".example.org"}}]}):
            with patch.object(reader, "_post", return_value=bad) as transport:
                with self.assertRaises(ICloudPhotosError):
                    reader._fetch_sync()
                self.assertEqual(transport.call_count, 1)


class ICloudErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_album_errors_distinguish_cause_without_exposing_share_link(self):
        with TemporaryDirectory() as path:
            settings = Settings(album_url="", api_token="fixture-only-not-a-secret", data_dir=Path(path))
            db = Catalogue(Path(path) / "catalogue.sqlite3")
            service = FrameService(settings, None, db, ImagePipeline(settings.dimensions))
            with patch.object(ICloudPublicAlbum, "fetch", return_value=icloud("one")):
                await save_album_link("first", service, {"url": APPLE})
            for reason, label in (("access", "anonymen Zugriff"), ("empty", "keine Fotos"),
                                  ("network", "Verbindung"), ("timeout", "rechtzeitig"),
                                  ("unavailable", "vorübergehend"), ("response", "Albumformat")):
                with self.subTest(reason=reason), patch.object(ICloudPublicAlbum, "fetch",
                        side_effect=ICloudPhotosError(SIGNED, reason=reason)):
                    with self.assertRaises(HTTPException) as response:
                        await save_album_link("first", service, {"url": APPLE + ";new"})
                    self.assertEqual(response.exception.status_code, 502)
                    self.assertIn(label, response.exception.detail)
                    self.assertNotIn(SIGNED, response.exception.detail)
                    self.assertNotIn(APPLE, response.exception.detail)
                    self.assertEqual(db.get_state(FIRST_ALBUM_URL_KEY), APPLE)
                    self.assertTrue(db.get_photo("icloud:one", active_only=True))

    def test_transport_errors_do_not_mislabel_denial_as_network(self):
        from urllib.error import URLError
        self.assertEqual(ICloudPhotosError.from_http(403).reason, "access")
        self.assertEqual(ICloudPhotosError.from_http(429).reason, "unavailable")
        self.assertEqual(ICloudPhotosError.from_transport(URLError(TimeoutError())).reason, "timeout")
        self.assertEqual(ICloudPhotosError.from_transport(URLError("DNS")).reason, "network")


class CloudKitOriginalAndThumbnailTests(unittest.TestCase):
    def test_albums_without_medium_jpeg_load_original_or_thumbnail(self):
        from frame_app.sources.icloud_cloudkit import ICloudCloudKitAlbum
        for original_kind, size, expected in (
            ("public.jpeg", 52001, "original"), ("public.png", 52001, "original"),
            ("public.heic", 52001, "thumb"), ("public.jpeg", 40 * 1024 * 1024, "thumb"),
        ):
            with self.subTest(original_kind=original_kind, size=size):
                asset, master = CloudKitTests.sample()
                fields = master["fields"]
                del fields["resJPEGMedRes"]
                fields.update({key: {"value": value} for key, value in {
                    "resOriginalRes": {"downloadURL": "https://cvws-h2.icloud-content.com/S/original"},
                    "resOriginalFileType": original_kind, "resOriginalFileSize": size,
                    "resOriginalWidth": 1600, "resOriginalHeight": 900,
                    "resJPEGThumbRes": {"downloadURL": "https://cvws-h2.icloud-content.com/S/thumb"},
                    "resJPEGThumbFileType": "public.jpeg", "resJPEGThumbWidth": 320, "resJPEGThumbHeight": 180,
                }.items()})
                result = ICloudCloudKitAlbum._photos({asset["recordName"]: asset,
                                                      master["recordName"]: master})
                self.assertTrue(result[0].url.endswith("/" + expected))
                self.assertEqual((result[0].width, result[0].height),
                                 (1600, 900) if expected == "original" else (320, 180))
