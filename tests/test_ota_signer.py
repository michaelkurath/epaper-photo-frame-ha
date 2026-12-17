import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("ota_signer", Path(__file__).parents[1] / "scripts" / "forma-ota-sign.py")
ota = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ota)


class OtaSigningTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.key = self.root / "ephemeral.pem"
        self.key.write_bytes(ota.openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:prime256v1"))
        self.der, self.pem = ota.public_key(self.key)
        header = bytearray(256)
        header[0:2] = b"\xe9\x01"
        header[12:14] = b"\x09\x00"
        header[32:36] = b"\x32\x54\xcd\xab"
        self.image = bytes(header) + b"FORMA-OTA-1:spectra_7_3_ee04:2:\x00" + ota.RELEASE + self.pem + b"\x00"

    def run_cli(self, *args):
        return subprocess.run([sys.executable, SPEC.origin, *args], capture_output=True)

    def test_pinned_key_and_version_in_local_header(self):
        path = self.root / "ota.local.h"
        result = self.run_cli("header", "--key", str(self.key), "--version", "2", "--header", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("#define FORMA_OTA_VERSION 2", path.read_text())
        self.assertIn("BEGIN PUBLIC KEY", path.read_text())
        self.assertNotIn("PRIVATE KEY", path.read_text())
        self.assertNotEqual(self.run_cli("header", "--key", str(self.key), "--version", "3", "--header", str(path)).returncode, 0)
        result = self.run_cli("public-key", "--key", str(self.key))
        self.assertEqual(base64.b64decode(result.stdout), self.der)

    def test_signature_binds_profile_version_size_digest(self):
        image, manifest = self.root / "app.bin", self.root / "manifest.json"
        image.write_bytes(self.image)
        result = self.run_cli("sign", "--key", str(self.key), "--version", "2", "--image", str(image), "--manifest", str(manifest))
        self.assertEqual(result.returncode, 0, result.stderr)
        m = json.loads(manifest.read_text())
        self.assertEqual(m["sha256"], hashlib.sha256(self.image).hexdigest())
        self.assertEqual(m["version"], 2)
        self.assertEqual(m["size"], len(self.image))
        sig, pub = self.root / "sig.der", self.root / "public.pem"
        sig.write_bytes(base64.b64decode(m["signature"]))
        pub.write_bytes(self.pem)
        signed = ota.manifest_input(m["profile"], m["version"], m["size"], m["sha256"])
        self.assertIn(b"Verified OK", ota.openssl("dgst", "-sha256", "-verify", pub, "-signature", sig, data=signed))
        for tampered in (
            signed.replace(b"spectra_7_3_ee04", b"spectra_13_3_ee02"),
            signed.replace(b"\n2\n", b"\n3\n"),
            signed.replace(f'\n{m["size"]}\n'.encode(), b"\n1\n"),
            signed.replace(m["sha256"].encode(), b"0" * 64),
        ):
            with self.subTest(tampered=tampered), self.assertRaises(ValueError):
                ota.openssl("dgst", "-sha256", "-verify", pub, "-signature", sig, data=tampered)

    def test_dashboard_accepts_cli_manifest_and_refuses_tampered_binary(self):
        from cryptography.hazmat.primitives.serialization import load_der_public_key
        from frame_app.ota import OtaPackage, OtaPackageError

        image, manifest = self.root / "app.bin", self.root / "manifest.json"
        image.write_bytes(self.image)
        result = self.run_cli("sign", "--key", str(self.key), "--version", "2", "--image", str(image), "--manifest", str(manifest))
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest_bytes = manifest.read_bytes()
        package = len(manifest_bytes).to_bytes(4, "big") + manifest_bytes + self.image
        pub = load_der_public_key(self.der)
        self.assertEqual(OtaPackage.parse(package, pub).image, self.image)
        with self.assertRaises(OtaPackageError):
            OtaPackage.parse(package[:-1] + b"Z", pub)

    def test_wrong_board_version_size_credentials_or_key_refused(self):
        cases = (
            self.image.replace(b"\x09\x00", b"\x02\x00", 1),
            self.image.replace(b"\x32\x54\xcd\xab", b"\0" * 4, 1),
            self.image.replace(b"ee04:2:", b"ee04:1:"),
            self.image + b"FORMA-OTA-1:spectra_7_3_ee04:3:\x00",
            self.image.replace(ota.RELEASE, b"BOOTSTRAP"),
            self.image.replace(self.pem, b"other-key"),
            self.image + b"a" * ota.MAX_IMAGE,
        )
        for image in cases:
            with self.subTest(head=image[:16], size=len(image)), self.assertRaises(ValueError):
                ota.verify_build(image, 2, self.pem)
