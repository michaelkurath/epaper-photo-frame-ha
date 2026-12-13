from __future__ import annotations

import asyncio
import html
import json
from collections.abc import Callable
from http.client import HTTPException
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from frame_app.models import AlbumSnapshot, SourcePhoto


class GooglePhotosError(RuntimeError):
    """A public Google Photos album could not be read safely."""


def _allowed_https_url(url: str, accepts_host: Callable[[str], bool]) -> bool:
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url) or "\\" in url:
        return False
    try:
        parsed = urlparse(url)
        return (parsed.scheme == "https" and accepts_host(parsed.hostname or "")
                and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443))
    except ValueError:
        return False


def is_google_image_url(url: str) -> bool:
    return _allowed_https_url(url, lambda host: host == "googleusercontent.com"
                              or host.endswith(".googleusercontent.com"))


class _RestrictedRedirects(HTTPRedirectHandler):
    def __init__(self, validate_url: Callable[[str], bool]) -> None:
        self.validate_url = validate_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.validate_url(newurl):
            raise GooglePhotosError("Unexpected redirect from Google Photos")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_google_image(request: Request, *, timeout: int):
    if not is_google_image_url(request.full_url):
        raise GooglePhotosError("Invalid Google Photos image URL")
    return build_opener(_RestrictedRedirects(is_google_image_url)).open(request, timeout=timeout)


class _CanonicalParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.url: str | None = None

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() != "link":
            return
        values = {key.lower(): value for key, value in attrs}
        rel = (values.get("rel") or "").lower().split()
        if "canonical" in rel and values.get("href"):
            self.url = html.unescape(values["href"] or "")


class GooglePhotosPublicAlbum:
    """Read a public share using Google's unauthenticated Photos web RPC."""

    _album_rpc = "snAcKc"
    _rpc_url = "https://photos.google.com/_/PhotosUi/data/batchexecute"
    _allowed_input_hosts = {"photos.google.com", "photos.app.goo.gl"}

    def __init__(
        self,
        album_url: str,
        *,
        max_pages: int = 100,
    ) -> None:
        self.album_url = album_url
        self.max_pages = max_pages
        self._validate_input_url(album_url)

    @classmethod
    def _validate_input_url(cls, url: str) -> None:
        if not cls.is_share_url(url):
            raise GooglePhotosError("Only HTTPS Google Photos share links are allowed")

    @classmethod
    def is_share_url(cls, url: str) -> bool:
        return _allowed_https_url(url, cls._allowed_input_hosts.__contains__)

    @staticmethod
    def _open(request: Request, *, timeout: int):
        return build_opener(_RestrictedRedirects(GooglePhotosPublicAlbum.is_share_url)).open(
            request, timeout=timeout
        )

    @staticmethod
    def _canonical_from_html(page: str) -> str:
        parser = _CanonicalParser()
        parser.feed(page)
        if not parser.url:
            raise GooglePhotosError("The album page has no canonical share link")
        return parser.url

    @staticmethod
    def _album_identity(canonical_url: str, input_url: str) -> tuple[str, str]:
        if not _allowed_https_url(canonical_url, lambda host: host == "photos.google.com"):
            raise GooglePhotosError("The canonical album link is not Google Photos")
        canonical = urlparse(canonical_url)
        parts = [part for part in canonical.path.split("/") if part]
        album_id = parts[-1] if parts else ""
        key = parse_qs(canonical.query).get("key", [""])[0]
        if not key:
            key = parse_qs(urlparse(input_url).query).get("key", [""])[0]
        if not album_id or not key:
            raise GooglePhotosError("Album id or share key is missing")
        return album_id, key

    @staticmethod
    def _decode_rpc(text: str, rpc_id: str) -> list[object]:
        clean = text.lstrip()
        if clean.startswith(")]}'"):
            clean = clean[4:].lstrip()
        try:
            envelope = json.loads(clean)
        except json.JSONDecodeError as exc:
            raise GooglePhotosError("Google Photos returned invalid RPC data") from exc

        if not isinstance(envelope, list):
            raise GooglePhotosError("Google Photos returned invalid RPC data")
        for row in envelope:
            if isinstance(row, list) and len(row) > 2 and row[1] == rpc_id:
                try:
                    payload = json.loads(row[2])
                except (TypeError, json.JSONDecodeError) as exc:
                    raise GooglePhotosError("Google Photos RPC payload is invalid") from exc
                if isinstance(payload, list):
                    return payload
        raise GooglePhotosError("Google Photos RPC response is missing album data")

    def _rpc_page(
        self, album_id: str, key: str, token: object | None
    ) -> list[object]:
        argument = json.dumps(
            [album_id, token, None, key], separators=(",", ":")
        )
        request = [[[self._album_rpc, argument]]]
        body = urlencode(
            {"f.req": json.dumps(request, separators=(",", ":"))}
        ).encode("utf-8")
        network_request = Request(
            self._rpc_url,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "User-Agent": "ePaperPhotoFrame/0.1",
            },
        )
        with self._open(network_request, timeout=30) as response:
            text = response.read().decode("utf-8", "replace")
        return self._decode_rpc(text, self._album_rpc)

    @staticmethod
    def _photos_from_payload(
        payload: list[object], *, require_complete: bool = False
    ) -> list[SourcePhoto]:
        raw_items = payload[1] if len(payload) > 1 else None
        if not isinstance(raw_items, list):
            if require_complete:
                raise GooglePhotosError("Incomplete Google Photos item list")
            return []
        photos: list[SourcePhoto] = []
        for item in raw_items:
            if not isinstance(item, list) or len(item) < 2:
                continue
            photo_id, image_data = item[0], item[1]
            if not isinstance(photo_id, str) or not isinstance(image_data, list):
                continue
            if not image_data or not isinstance(image_data[0], str):
                continue
            url = image_data[0]
            if not photo_id or not is_google_image_url(url):
                continue
            width = image_data[1] if len(image_data) > 1 else None
            height = image_data[2] if len(image_data) > 2 else None
            created_at = item[2] if len(item) > 2 else None
            photos.append(
                SourcePhoto(
                    id=photo_id,
                    url=url,
                    width=width if isinstance(width, int) else None,
                    height=height if isinstance(height, int) else None,
                    created_at=created_at if isinstance(created_at, int) else None,
                )
            )
        if require_complete and len(photos) != len(raw_items):
            raise GooglePhotosError("Incomplete Google Photos items")
        return photos

    def _fetch_sync(self) -> AlbumSnapshot:
        try:
            request = Request(
                self.album_url, headers={"User-Agent": "ePaperPhotoFrame/0.1"}
            )
            with self._open(request, timeout=30) as response:
                page = response.read().decode("utf-8", "replace")
            canonical = self._canonical_from_html(page)
            album_id, key = self._album_identity(canonical, self.album_url)

            title = "Google Photos"
            token: object | None = None
            photos: list[SourcePhoto] = []
            seen: set[str] = set()
            seen_tokens: set[str] = set()
            for _ in range(self.max_pages):
                payload = self._rpc_page(album_id, key, token)
                details = payload[3] if len(payload) > 3 else []
                if isinstance(details, list) and len(details) > 1:
                    if isinstance(details[1], str) and details[1].strip():
                        title = details[1].strip()
                if len(payload) < 3:
                    raise GooglePhotosError("Incomplete Google Photos page")
                for photo in self._photos_from_payload(payload, require_complete=True):
                    if photo.id not in seen:
                        photos.append(photo)
                        seen.add(photo.id)
                token = payload[2]
                if token is None or token == "":
                    break
                if not isinstance(token, str) or token in seen_tokens:
                    raise GooglePhotosError("Incomplete Google Photos pagination")
                seen_tokens.add(token)
            else:
                raise GooglePhotosError("Album pagination exceeded the safety limit")

            if not photos:
                raise GooglePhotosError("The public album contains no readable photos")
            return AlbumSnapshot(id=album_id, title=title, photos=tuple(photos))
        except GooglePhotosError:
            raise
        except (OSError, HTTPException, ValueError) as exc:
            raise GooglePhotosError("Google Photos could not be reached") from exc

    async def fetch(self) -> AlbumSnapshot:
        return await asyncio.to_thread(self._fetch_sync)
