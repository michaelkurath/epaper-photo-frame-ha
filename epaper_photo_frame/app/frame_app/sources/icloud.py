"""Read public iCloud Shared Albums (Apple's undocumented web protocol)."""

from __future__ import annotations

import asyncio
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.sources.google_photos import _allowed_https_url


class ICloudPhotosError(RuntimeError):
    """A public iCloud album could not be read safely."""

    def __init__(self, message: str, *, reason: str = "response") -> None:
        super().__init__(message)
        self.reason = reason

    @classmethod
    def from_http(cls, status: int) -> ICloudPhotosError:
        if status in {401, 403, 404, 410}:
            return cls("iCloud denied or could not find the requested album", reason="access")
        if status == 429 or status >= 500:
            return cls("iCloud is temporarily unavailable", reason="unavailable")
        return cls("Unexpected status from iCloud")

    @classmethod
    def from_transport(cls, exc: Exception) -> ICloudPhotosError:
        cause = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(cause, TimeoutError):
            return cls("iCloud request timed out", reason="timeout")
        if isinstance(exc, (OSError, HTTPException)):
            return cls("iCloud request failed", reason="network")
        return cls("iCloud returned invalid album data")


class _OnlyAppleImages(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_icloud_image_url(newurl):
            raise ICloudPhotosError("Unexpected iCloud image redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward an album token or POST body to a standard redirect.
        return None


def is_icloud_image_url(url: str) -> bool:
    return _allowed_https_url(url, lambda host: host == "icloud-content.com"
                              or host.endswith(".icloud-content.com"))


def open_icloud_image(request: Request, *, timeout: int):
    if not is_icloud_image_url(request.full_url):
        raise ICloudPhotosError("Invalid iCloud image URL")
    return build_opener(_OnlyAppleImages()).open(request, timeout=timeout)


class ICloudPublicAlbum:
    _initial_host = "p101-sharedstreams.icloud.com"
    _partition = re.compile(r"p[0-9]{1,3}-sharedstreams\.icloud\.com")
    _token_pattern = r"[A-Za-z0-9_-]{6,128}"
    _guid_pattern = r"[A-Za-z0-9_-]{1,128}"
    _json_limit = 8 * 1024 * 1024

    def __init__(self, album_url: str) -> None:
        if not self.is_share_url(album_url):
            raise ICloudPhotosError("Not a public iCloud Shared Album link")
        self.token = urlparse(album_url).fragment.split(";", 1)[0]
        self.host = self._initial_host

    @classmethod
    def is_share_url(cls, url: str) -> bool:
        if not _allowed_https_url(url, lambda host: host in {"www.icloud.com", "icloud.com"}):
            return False
        parsed = urlparse(url)
        return (parsed.path in {"/sharedalbum", "/sharedalbum/"}
                and not parsed.query
                and re.fullmatch(
                    rf"{cls._token_pattern}(?:;{cls._guid_pattern})?", parsed.fragment
                ) is not None)

    @classmethod
    def _decode(cls, response) -> dict:
        raw = response.read(cls._json_limit + 1)
        if len(raw) > cls._json_limit:
            raise ICloudPhotosError("iCloud album response exceeds the size limit")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ICloudPhotosError("iCloud returned invalid album data")
        return result

    @staticmethod
    def _open(request: Request):
        return build_opener(_NoRedirects()).open(request, timeout=15)

    def _post(self, operation: str, payload: dict) -> dict:
        seen: set[str] = set()
        for _ in range(4):
            seen.add(self.host)
            request = Request(
                f"https://{self.host}/{self.token}/sharedstreams/{operation}",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "Origin": "https://www.icloud.com",
                         "User-Agent": "ePaperPhotoFrame/0.1"},
            )
            try:
                with self._open(request) as response:
                    data = self._decode(response)
                    hint = response.headers.get("X-Apple-MMe-Host")
                    if hint and self._partition.fullmatch(hint):
                        self.host = hint
                    return data
            except HTTPError as exc:
                with exc:
                    if exc.code != 330:
                        raise ICloudPhotosError.from_http(exc.code) from None
                    new_host = (exc.headers.get("X-Apple-MMe-Host")
                                or self._decode(exc).get("X-Apple-MMe-Host"))
                if (not isinstance(new_host, str) or not self._partition.fullmatch(new_host)
                        or new_host in seen):
                    raise ICloudPhotosError("Unexpected iCloud album partition") from None
                self.host = new_host
        raise ICloudPhotosError("Too many iCloud album redirects")

    @staticmethod
    def _dimension(value: object) -> int | None:
        return (int(value) if (
            type(value) is int and 0 < value <= 100_000
            or isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value)
            and int(value) > 0
        ) else None)

    @staticmethod
    def _asset_url(payload: dict, checksum: str) -> str | None:
        items, locations = payload.get("items"), payload.get("locations", {})
        if not isinstance(items, dict) or not isinstance(locations, dict):
            return None
        item = items.get(checksum)
        if not isinstance(item, dict) or not isinstance(path := item.get("url_path"), str):
            return None
        if is_icloud_image_url(path):
            return path
        location = item.get("url_location")
        if not isinstance(location, str) or not path.startswith("/") or path.startswith("//"):
            return None
        record = locations.get(location, {})
        if not isinstance(record, dict) or record.get("scheme", "https") != "https":
            return None
        hosts = record.get("hosts", [location])
        if not isinstance(hosts, list):
            return None
        return next(
            (url for host in hosts if isinstance(host, str)
             and re.fullmatch(r"[A-Za-z0-9.-]+", host)
             and is_icloud_image_url(url := f"https://{host}{path}")),
            None,
        )

    def _fetch_sync(self) -> AlbumSnapshot:
        try:
            self.host = self._initial_host
            stream = self._post("webstream", {"streamCtag": None})
            raw = stream.get("photos")
            if not isinstance(raw, list) or len(raw) > 5000:
                raise ICloudPhotosError("Invalid iCloud photo list")
            photos: dict[str, list[tuple[int, str, int | None, int | None]]] = {}
            for item in raw:
                if not isinstance(item, dict):
                    raise ICloudPhotosError("Incomplete iCloud photo list")
                if str(item.get("mediaAssetType", "")).lower() in {"video", "movie"}:
                    continue
                guid, derivatives = item.get("photoGuid"), item.get("derivatives")
                if (not isinstance(guid, str) or not re.fullmatch(self._guid_pattern, guid)
                        or not isinstance(derivatives, dict)):
                    raise ICloudPhotosError("Incomplete iCloud photo information")
                options = []
                for rendition in derivatives.values():
                    if not isinstance(rendition, dict):
                        continue
                    checksum = rendition.get("checksum")
                    if isinstance(checksum, str) and checksum:
                        w = self._dimension(rendition.get("width"))
                        h = self._dimension(rendition.get("height"))
                        options.append(((w or 0) * (h or 0), checksum, w, h))
                if not options:
                    raise ICloudPhotosError("Incomplete iCloud image information")
                photos[guid] = sorted(options, key=lambda option: option[0], reverse=True)

            guids = list(photos)
            images = []
            for offset in range(0, len(guids), 100):
                batch = guids[offset:offset + 100]
                assets = self._post("webasseturls", {"photoGuids": batch})
                for guid in batch:
                    for _, checksum, width, height in photos[guid]:
                        url = self._asset_url(assets, checksum)
                        if url:
                            images.append(SourcePhoto(f"icloud:{guid}", url, width, height))
                            break
                    else:
                        # Don't silently replace a previously complete snapshot with a partial one.
                        raise ICloudPhotosError("Incomplete iCloud image URLs")
            if not images:
                raise ICloudPhotosError("The iCloud album contains no readable photos", reason="empty")
            title = stream.get("streamName")
            return AlbumSnapshot(f"icloud:{self.token}",
                                 title.strip()[:200] if isinstance(title, str) and title.strip()
                                 else "iCloud Fotos", tuple(images))
        except (OSError, HTTPException, ValueError) as exc:
            raise ICloudPhotosError.from_transport(exc) from None

    async def fetch(self) -> AlbumSnapshot:
        return await asyncio.to_thread(self._fetch_sync)
