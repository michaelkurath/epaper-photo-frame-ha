from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from frame_app.config import DISPLAY_MODEL_13_3, DISPLAY_MODEL_7_3, Settings
from frame_app.main import app, lifespan
from frame_app.ota import MAX_PACKAGE_BYTES, OtaManifest, PACKAGE_MEDIA_TYPE
from frame_app.service import FrameService


TOKEN = "synthetic-ee04-device-token"
ADMIN_HEADERS = {"X-Forma-OTA": "1", "Content-Type": PACKAGE_MEDIA_TYPE}
ADMIN = "/api/firmware-update/staged"
MANIFEST = "/api/device/ota/manifest"
IMAGE = "/api/device/ota/image/"
IMAGE_BYTES = b"\xe9" + bytes(range(256)) * 4


async def call(method, path, body=b"", *, headers=None, chunks=None):
    outgoing = []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path, "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "server": ("fixture", 80),
    }
    messages = iter(chunks if chunks is not None else [body])
    count = len(chunks) if chunks is not None else 1

    async def receive():
        nonlocal count
        count -= 1
        return {"type": "http.request", "body": next(messages), "more_body": count > 0}

    async def send(event):
        outgoing.append(event)

    await app(scope, receive, send)
    response = b"".join(event.get("body", b"") for event in outgoing)
    return outgoing[0]["status"], dict(outgoing[0]["headers"]), response


def bundle(manifest, image=IMAGE_BYTES):
    raw = json.dumps(manifest).encode()
    return len(raw).to_bytes(4, "big") + raw + image


class OtaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.key_config = base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )).decode()
        self.addCleanup(patch.stopall)
        patch.object(FrameService, "background_sync", lambda _: asyncio.Event().wait()).start()
        self.device = {"Authorization": f"Bearer {TOKEN}"}

    def settings(self, public_key=None, model=DISPLAY_MODEL_7_3):
        return patch.object(Settings, "load", return_value=Settings(
            album_url="", api_token=TOKEN, data_dir=self.directory, display_model=model,
            ota_public_key=self.key_config if public_key is None else public_key,
        ))

    def manifest(self, *, key=None, version=17, image=IMAGE_BYTES):
        manifest = OtaManifest(
            profile=DISPLAY_MODEL_7_3, version=version, size=len(image),
            sha256=hashlib.sha256(image).hexdigest(), signature="pending-signature",
        )
        signature = (key or self.key).sign(manifest.signed_message(), ec.ECDSA(hashes.SHA256()))
        return {**manifest.model_dump(), "signature": base64.b64encode(signature).decode()}

    async def test_ingress_stages_persists_auth_download_and_cancel(self):
        manifest = self.manifest()
        path = IMAGE + manifest["sha256"]
        with self.settings():
            async with lifespan(app):
                self.assertEqual((await call("GET", MANIFEST))[0], 401)
                self.assertEqual((await call("GET", MANIFEST, headers=self.device))[0], 204)
                self.assertEqual((await call("PUT", ADMIN, bundle(manifest)))[0], 403)
                self.assertEqual((await call("PUT", ADMIN, bundle(manifest), headers=ADMIN_HEADERS))[0], 200)
                self.assertEqual((await call("GET", path))[0], 401)
                self.assertEqual((await call("GET", IMAGE + "1" * 64, headers=self.device))[0], 404)
                self.assertEqual((await call("PUT", path, bundle(manifest), headers=self.device))[0], 405)
            async with lifespan(app):
                status, headers, body = await call("GET", MANIFEST, headers=self.device)
                self.assertEqual((status, json.loads(body)), (200, manifest))
                self.assertEqual(headers[b"cache-control"], b"no-store")
                status, headers, body = await call("GET", path, headers=self.device)
                self.assertEqual((status, body), (200, IMAGE_BYTES))
                self.assertEqual(int(headers[b"content-length"]), len(IMAGE_BYTES))
                self.assertEqual(headers[b"cache-control"], b"no-store")
                self.assertEqual((await call("DELETE", ADMIN))[0], 403)
                self.assertEqual((await call("DELETE", ADMIN, headers=ADMIN_HEADERS))[0], 204)
                self.assertEqual((await call("GET", MANIFEST, headers=self.device))[0], 204)
                self.assertEqual((await call("GET", path, headers=self.device))[0], 404)

    async def test_bad_package_does_not_replace_existing_staged_release(self):
        manifest = self.manifest()
        with self.settings():
            async with lifespan(app):
                self.assertEqual((await call("PUT", ADMIN, bundle(manifest), headers=ADMIN_HEADERS))[0], 200)
                for rejected in [
                    bundle({**manifest, "profile": DISPLAY_MODEL_13_3}),
                    bundle({**manifest, "version": manifest["version"] + 1}),
                    bundle({**manifest, "version": "17"}),
                    bundle({**manifest, "signature": "not|base64"}),
                    bundle(self.manifest(key=ec.generate_private_key(ec.SECP256R1()))),
                    bundle(manifest, IMAGE_BYTES[:-1]),
                    bundle(manifest, IMAGE_BYTES[::-1]),
                    bundle(self.manifest(image=b"wrong"), b"wrong"),
                    b"\xff\xff\xff\xffwrong",
                ]:
                    self.assertEqual((await call("PUT", ADMIN, rejected, headers=ADMIN_HEADERS))[0], 422)
                code, _, _ = await call("PUT", ADMIN, headers=ADMIN_HEADERS, chunks=[
                    b"a" * MAX_PACKAGE_BYTES, b"b"
                ])
                self.assertEqual(code, 413)
                status, _, body = await call("GET", MANIFEST, headers=self.device)
                self.assertEqual((status, json.loads(body)), (200, manifest))

    async def test_disabled_invalid_key_and_other_profile_do_not_offer_existing_release(self):
        blob = bundle(self.manifest())
        with self.settings():
            async with lifespan(app):
                self.assertEqual((await call("PUT", ADMIN, blob, headers=ADMIN_HEADERS))[0], 200)
        other_key = ec.generate_private_key(ec.SECP256R1()).public_key()
        other_key_setting = base64.b64encode(other_key.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )).decode()
        for key, profile in [("", DISPLAY_MODEL_7_3), ("invalid", DISPLAY_MODEL_7_3),
                             (self.key_config, DISPLAY_MODEL_13_3),
                             (other_key_setting, DISPLAY_MODEL_7_3)]:
            with self.settings(key, profile):
                async with lifespan(app):
                    code, _, body = await call("GET", ADMIN)
                    self.assertEqual(code, 200)
                    status = json.loads(body)
                    self.assertIsNone(status["staged"])
                    self.assertEqual(status["supported"], profile == DISPLAY_MODEL_7_3)
                    self.assertEqual(status["enabled"], key == other_key_setting)
                    self.assertEqual((await call("GET", MANIFEST, headers=self.device))[0], 204)
                    if not status["enabled"]:
                        self.assertEqual((await call("PUT", ADMIN, blob, headers=ADMIN_HEADERS))[0], 409)


if __name__ == "__main__":
    unittest.main()
