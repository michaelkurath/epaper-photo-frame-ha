from __future__ import annotations

import hashlib
import ipaddress
from io import BytesIO
from urllib.parse import urlsplit
import re

from PIL import Image, ImageOps

MIB = 1024 * 1024
MAX_UPLOAD = 12 * MIB
DEFAULT_LIMIT_MIB = 256
MAX_LIMIT_MIB = 2048
LIMIT_KEY = "local_photo_limit_mib"
INVITE_KEY = "local_photo_invite_hash"
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "HEIC", "AVIF"}


def invitation_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def local_base_url(value: str) -> str:
    if len(value) > 300 or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        raise ValueError
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or (parsed.port is not None and not 0 < parsed.port <= 65535)):
        raise ValueError
    address = parsed.hostname
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+local", address, re.I | re.ASCII):
            raise ValueError from None
    else:
        networks = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
        if not any(ip in net for net in networks):
            raise ValueError
    return f"{parsed.scheme}://{parsed.netloc}"


def normalize_photo(data: bytes) -> tuple[bytes, int, int]:
    Image.init()
    # Downsize only the copy stored by Forma; originals stay on the sender's device.
    try:
        with Image.open(BytesIO(data), formats=sorted(ALLOWED_FORMATS & Image.OPEN.keys())) as image:
            if image.format not in ALLOWED_FORMATS or image.width * image.height > 30_000_000:
                raise ValueError
            if getattr(image, "is_animated", False):
                raise ValueError
            rotated = ImageOps.exif_transpose(image)
            rotated.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
            rgb = Image.new("RGB", rotated.size, "white")
            if "A" in rotated.getbands() or "transparency" in rotated.info:
                rgba = rotated.convert("RGBA")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb.paste(rotated.convert("RGB"))
            out = BytesIO()
            rgb.save(out, format="JPEG", quality=87, optimize=True)
            return out.getvalue(), rgb.width, rgb.height
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("Dieses Bildformat oder diese Bildgrösse wird nicht unterstützt.") from None
