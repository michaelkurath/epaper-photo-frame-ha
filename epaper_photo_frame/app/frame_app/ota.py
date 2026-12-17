"""Bounded, local staging for signed EE04 app images.

One atomically replaced package per HA add-on instance. The device still
validates the signed manifest and image itself, without trusting the server.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import tempfile

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from frame_app.config import DISPLAY_MODEL_7_3, Settings

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 2048
MAX_PACKAGE_BYTES = 4 + MAX_MANIFEST_BYTES + MAX_IMAGE_BYTES
PACKAGE_MEDIA_TYPE = "application/vnd.forma.ota"
NO_STORE = {"Cache-Control": "no-store"}
_PACKAGE_FILENAME = "firmware-staged-7-3.ota"


class OtaPackageError(ValueError):
    """A validation error safe to show to an administrator."""


class OtaManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    profile: str = Field(pattern=r"^spectra_7_3_ee04$")
    version: int = Field(ge=1, le=2**31 - 1)
    size: int = Field(ge=1, le=MAX_IMAGE_BYTES)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    signature: str = Field(min_length=8, max_length=100)

    def signed_message(self) -> bytes:
        return (
            f"FORMA-OTA-1\n{self.profile}\n{self.version}\n"
            f"{self.size}\n{self.sha256}\n"
        ).encode("ascii")


@dataclass(frozen=True, slots=True)
class OtaPackage:
    manifest: OtaManifest
    image: bytes

    @classmethod
    def parse(cls, body: bytes, public_key: ec.EllipticCurvePublicKey) -> OtaPackage:
        manifest_size = int.from_bytes(body[:4], "big")
        if not 1 <= manifest_size <= MAX_MANIFEST_BYTES or len(body) <= 4 + manifest_size:
            raise OtaPackageError("Ungültiges Updatepaket.")
        try:
            manifest = OtaManifest.model_validate_json(body[4 : 4 + manifest_size])
            signature = base64.b64decode(manifest.signature, validate=True)
        except (ValidationError, ValueError, binascii.Error) as exc:
            raise OtaPackageError("Ungültiges Firmware-Manifest.") from exc
        try:
            public_key.verify(signature, manifest.signed_message(), ec.ECDSA(hashes.SHA256()))
        except (InvalidSignature, ValueError) as exc:
            raise OtaPackageError("Firmware-Signatur passt nicht zum hinterlegten Schlüssel.") from exc

        image = body[4 + manifest_size :]
        # 0xe9 is the Espressif application image header magic. This is only a
        # sanity check; the signed app and device/bootloader checks are decisive.
        if len(image) != manifest.size or image[0] != 0xE9 or not hmac.compare_digest(
            hashlib.sha256(image).hexdigest(), manifest.sha256
        ):
            raise OtaPackageError("Firmware-Datei passt nicht zum signierten Manifest.")
        return cls(manifest, image)


def public_key_for(settings: Settings) -> ec.EllipticCurvePublicKey | None:
    if settings.display_model != DISPLAY_MODEL_7_3 or not settings.ota_public_key:
        return None
    try:
        key = serialization.load_der_public_key(
            base64.b64decode(settings.ota_public_key, validate=True)
        )
    except (ValueError, TypeError, UnsupportedAlgorithm, binascii.Error):
        return None
    return key if isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1) else None


class OtaStore:
    def __init__(self, settings: Settings) -> None:
        self.path = settings.data_dir / _PACKAGE_FILENAME
        self.public_key = public_key_for(settings)

    def read(self) -> OtaPackage | None:
        if self.public_key is None:
            return None
        try:
            with self.path.open("rb") as file:
                body = file.read(MAX_PACKAGE_BYTES + 1)
            if len(body) <= MAX_PACKAGE_BYTES:
                return OtaPackage.parse(body, self.public_key)
        except (OSError, OtaPackageError):
            # Invalid/old key, corrupted file, or absent package: nothing served.
            pass
        return None

    def stage(self, body: bytes) -> OtaManifest:
        if self.public_key is None:
            raise OtaPackageError("Der OTA-Signaturschlüssel ist nicht eingerichtet.")
        if len(body) > MAX_PACKAGE_BYTES:
            raise OtaPackageError("Das Updatepaket ist zu gross.")
        package = OtaPackage.parse(body, self.public_key)
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as file:
                tmp_name = file.name
                file.write(body)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if tmp_name is not None:
                Path(tmp_name).unlink(missing_ok=True)
        return package.manifest

    def cancel(self) -> None:
        self.path.unlink(missing_ok=True)
