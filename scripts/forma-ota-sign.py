#!/usr/bin/env python3
"""Prepare a Forma EE04 OTA package offline. Never transport the signing key."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

PROFILE = "spectra_7_3_ee04"
MAX_IMAGE = 2 * 1024 * 1024
MIN_IMAGE = 256
MARKER = rb"FORMA-OTA-1:spectra_7_3_ee04:([1-9][0-9]{0,9}):\x00"
RELEASE = b"FORMA-OTA-RELEASE-NO-SECRETS\x00"


def openssl(*args, data=None):
    p = subprocess.run(["openssl", *map(str, args)], input=data, capture_output=True, check=False)
    if p.returncode:
        raise ValueError("OpenSSL: " + p.stderr.decode(errors="replace").strip())
    return p.stdout


def valid_version(value):
    if not isinstance(value, int) or not 1 <= value <= 2147483647:
        raise ValueError("version must be 1–2147483647; increase it for every package")
    return value


def exclusive_write(path, data, mode=0o644):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode), "wb") as f:
        f.write(data)


def public_key(key):
    der = openssl("pkey", "-in", key, "-pubout", "-outform", "DER")
    # Canonical id-ecPublicKey + prime256v1 SPKI, with uncompressed point.
    prefix = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")
    if not der.startswith(prefix) or len(der) != 91:
        raise ValueError("signing key must be ECDSA P-256 (prime256v1)")
    pem = openssl("pkey", "-pubin", "-inform", "DER", data=der)
    return der, pem


def make_header(args):
    _, pem = public_key(args.key)
    version = valid_version(args.version)
    header = (
        '#pragma once\n'
        f'#define FORMA_OTA_VERSION {version}\n'
        f'#define FORMA_OTA_PUBLIC_KEY_PEM {json.dumps(pem.decode("ascii"))}\n'
    )
    exclusive_write(args.header, header.encode("ascii"))


def verify_build(image, version, pem):
    # Espressif app header starts at 0; app descriptor starts after image + first segment headers.
    if not (MIN_IMAGE <= len(image) <= MAX_IMAGE and image[0] == 0xE9
            and 1 <= image[1] <= 16 and image[12:14] == b"\x09\x00"
            and image[32:36] == b"\x32\x54\xcd\xab"):
        raise ValueError("expected a standalone ESP32-S3 application .bin up to 2 MiB, not bootloader/merged flash")
    versions = set(re.findall(MARKER, image))
    if versions != {str(version).encode()}:
        raise ValueError("the compiled EE04 OTA release marker does not match --version")
    if RELEASE not in image:
        raise ValueError("a release must be built without secrets.h; never package the USB bootstrap")
    if pem + b"\x00" not in image:
        raise ValueError("the compiled OTA trust key does not match the signing key")


def manifest_input(profile, version, size, digest):
    return f"FORMA-OTA-1\n{profile}\n{version}\n{size}\n{digest}\n".encode("ascii")


def sign(args):
    version = valid_version(args.version)
    _, pem = public_key(args.key)
    with args.image.open("rb") as f:
        image = f.read(MAX_IMAGE + 1)
    verify_build(image, version, pem)
    digest = hashlib.sha256(image).hexdigest()
    message = manifest_input(PROFILE, version, len(image), digest)
    with tempfile.TemporaryDirectory() as tmp:
        canonical = Path(tmp) / "manifest.txt"
        canonical.write_bytes(message)
        signature = openssl("dgst", "-sha256", "-sign", args.key, canonical)
    record = {
        "profile": PROFILE, "version": version, "size": len(image),
        "sha256": digest, "signature": base64.b64encode(signature).decode("ascii"),
    }
    exclusive_write(args.manifest, (json.dumps(record, indent=2) + "\n").encode("ascii"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    make = sub.add_parser("header", help="create ignored local firmware trust header")
    make.add_argument("--key", type=Path, required=True)
    make.add_argument("--version", type=int, required=True)
    make.add_argument("--header", type=Path, required=True)
    make.set_defaults(run=make_header)
    pub = sub.add_parser("public-key", help="print the DER/SPKI base64 for the HA add-on")
    pub.add_argument("--key", type=Path, required=True)
    pub.set_defaults(run=lambda args: print(base64.b64encode(public_key(args.key)[0]).decode("ascii")))
    package = sub.add_parser("sign", help="make detached OTA manifest for the release .bin")
    package.add_argument("--key", type=Path, required=True)
    package.add_argument("--version", type=int, required=True)
    package.add_argument("--image", type=Path, required=True)
    package.add_argument("--manifest", type=Path, required=True)
    package.set_defaults(run=sign)
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError) as exc:
        print(f"OTA package not prepared: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
