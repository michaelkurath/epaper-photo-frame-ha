from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import shutil
from uuid import uuid4
from collections import OrderedDict
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request

from PIL import Image, ImageOps

from frame_app.config import Settings
from frame_app.hq_dither import HQ_RENDER_VERSION
from frame_app.image_pipeline import (
    ImagePipeline, MAX_CROP_SCALE, MIN_CROP_SCALE, RENDER_CACHE_VERSION, SMART_BORDER_MODES,
)
from frame_app.local_photos import (
    DEFAULT_LIMIT_MIB, INVITE_KEY, LIMIT_KEY, MAX_UPLOAD, MIB, invitation_hash,
    local_base_url, normalize_photo,
)
from frame_app.models import AlbumSnapshot, StoredPhoto
from frame_app.sources.base import PhotoSource
from frame_app.sources.google_photos import (
    GooglePhotosError, GooglePhotosPublicAlbum, is_google_image_url, open_google_image,
)
from frame_app.sources.icloud_cloudkit import ICloudCloudKitAlbum
from frame_app.sources.icloud import (
    ICloudPhotosError, ICloudPublicAlbum, is_icloud_image_url, open_icloud_image,
)
from frame_app.storage import (
    Catalogue, DISPLAYED_PHOTO_KEY, FIRST_ALBUM_URL_KEY, SECOND_ALBUM_URL_KEY,
)


class AlbumLinkValidationError(ValueError):
    """A safe, user-facing validation error for an album link."""


def public_album_source(url: str) -> PhotoSource | None:
    if ICloudCloudKitAlbum.is_share_url(url):
        return ICloudCloudKitAlbum(url)
    if ICloudPublicAlbum.is_share_url(url):
        return ICloudPublicAlbum(url)
    if GooglePhotosPublicAlbum.is_share_url(url):
        return GooglePhotosPublicAlbum(url)
    return None


class FrameService:
    def __init__(
        self,
        settings: Settings,
        source: PhotoSource | None,
        catalogue: Catalogue,
        pipeline: ImagePipeline,
    ) -> None:
        self.settings = settings
        self.source = source
        self.catalogue = catalogue
        self.pipeline = pipeline
        self.original_dir = settings.data_dir / "cache" / "original"
        self.local_dir = settings.data_dir / "local_photos"
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.local_render_dir = settings.data_dir / "cache" / "local_rendered"
        self.local_render_dir.mkdir(parents=True, exist_ok=True)
        self._reconcile_local_files()
        self.local_upload_lock = asyncio.Lock()
        self.render_dir = settings.data_dir / "cache" / "rendered"
        self.original_dir.mkdir(parents=True, exist_ok=True)
        self.render_dir.mkdir(parents=True, exist_ok=True)
        self._sync_lock = asyncio.Lock()
        self._frame_lock = asyncio.Lock()
        self._thumbnail_slots = asyncio.Semaphore(3)
        self._thumbnail_cache: OrderedDict[str, bytes] = OrderedDict()

    @staticmethod
    def _local_id(photo_id: str) -> bool:
        return bool(re.fullmatch(r"local-[a-f0-9]{32}", photo_id))

    def _reconcile_local_files(self) -> None:
        # Recover from power loss between the filesystem write and SQLite commit.
        known = {row["id"] for row in self.catalogue.local_status()}
        for photo_id in known.copy():
            if self._local_id(photo_id) and not (self.local_dir / f"{photo_id}.jpg").is_file():
                self.catalogue.remove_local_photo(photo_id)
                known.remove(photo_id)
        for entry in self.local_dir.iterdir():
            if (entry.suffix in {".jpg", ".tmp"} and self._local_id(entry.stem)
                    and not entry.is_dir() and (entry.suffix == ".tmp" or entry.stem not in known)):
                entry.unlink()
        for entry in self.local_render_dir.iterdir():
            if self._local_id(entry.name) and entry.name not in known and entry.is_dir():
                shutil.rmtree(entry)

    def local_photo_status(self) -> dict:
        photos = self.catalogue.local_status()
        limit = int(self.catalogue.get_state(LIMIT_KEY) or DEFAULT_LIMIT_MIB) * MIB
        return {"enabled": bool(self.catalogue.get_state(INVITE_KEY)), "used_bytes": sum(p["bytes"] for p in photos),
                "limit_bytes": limit, "max_upload_bytes": MAX_UPLOAD, "photos": photos,
                "upload_port_hint": self.settings.upload_port_hint}

    def set_local_limit(self, limit_mib: int) -> dict:
        if limit_mib * MIB < self.local_photo_status()["used_bytes"]:
            raise ValueError("Das Limit liegt unter der aktuellen Belegung. Lösche zuerst Fotos.")
        self.catalogue.set_state(LIMIT_KEY, str(limit_mib))
        return self.local_photo_status()

    def authorize_family_upload(self, authorization: str | None) -> bool:
        saved = self.catalogue.get_state(INVITE_KEY)
        if not saved or not authorization or not re.fullmatch(r"Bearer [a-zA-Z0-9_-]{43}", authorization):
            return False
        return hmac.compare_digest(saved, invitation_hash(authorization[7:]))

    def create_local_invite(self, base_url: str) -> dict:
        from frame_app.local_qr import qr_data_url

        base_url = local_base_url(base_url)
        secret = secrets.token_urlsafe(32)
        url = f"{base_url}/family-upload#token={secret}"
        qr = qr_data_url(url)
        self.catalogue.set_state(INVITE_KEY, invitation_hash(secret))
        return {"url": url, "qr_png_data_url": qr}

    async def save_local_photo(self, data: bytes, *, authorization: str | None = None) -> dict:
        normalized, width, height = await asyncio.to_thread(normalize_photo, data)
        async with self._frame_lock:
            if authorization is not None and not self.authorize_family_upload(authorization):
                raise PermissionError
            status = self.local_photo_status()
            size = len(normalized)
            if status["used_bytes"] + size > status["limit_bytes"] or len(status["photos"]) >= 1000:
                raise OverflowError
            # Reserve disk space for Home Assistant and avoid stranding the host at 100%.
            if shutil.disk_usage(self.local_dir).free < size + 32 * MIB:
                raise OverflowError
            photo_id = "local-" + uuid4().hex
            target = self.local_dir / f"{photo_id}.jpg"
            temporary = target.with_suffix(".tmp")
            try:
                with temporary.open("xb") as output:
                    output.write(normalized)
                temporary.replace(target)
                self.catalogue.add_local_photo(photo_id, width, height, size)
            except Exception:
                temporary.unlink(missing_ok=True)
                target.unlink(missing_ok=True)
                raise
            return next(p for p in self.catalogue.local_status() if p["id"] == photo_id)

    async def delete_local_photo(self, photo_id: str) -> bool:
        if not self._local_id(photo_id):
            return False
        async with self._frame_lock:
            if not self.catalogue.remove_local_photo(photo_id):
                return False
            (self.local_dir / f"{photo_id}.jpg").unlink(missing_ok=True)
            shutil.rmtree(self.local_render_dir / photo_id, ignore_errors=True)
            self._thumbnail_cache.pop(photo_id, None)
            return True

    @staticmethod
    def _cache_key(photo_id: str) -> str:
        return hashlib.sha256(photo_id.encode("utf-8")).hexdigest()

    def _paths(self, photo_id: str) -> tuple[Path, Path, Path]:
        key = self._cache_key(photo_id)
        focus = self.catalogue.get_framing(photo_id)
        focus_key = "auto" if focus is None else f"{focus[0]:.6f},{focus[1]:.6f}"
        if focus is not None and focus[2] is not None:
            focus_key += f",{focus[2]:.6f},white-padding-v1"
        border_key = ":border-auto-v1" if self.settings.fit_mode == "smart" and self.settings.smart_border == "auto" else ""
        onnx_key = ":onnx-pilot-v1" if focus is None and self.settings.fit_mode == "smart" and self.settings.smart_focus_engine == "onnx" else ""
        hq_key = f":{HQ_RENDER_VERSION}" if self.settings.dither_engine == "hq" and self.settings.dither and self.settings.dither_strength > 0 else ""
        render_key = self._cache_key(
            f"{RENDER_CACHE_VERSION}:{photo_id}:{self.settings.display_model}:"
            f"{self.settings.orientation}:"
            f"{self.settings.fit_mode}:"
            f"{self.settings.smart_unused_percent}:{int(self.settings.dither)}:"
            f"{self.settings.dither_strength}:{focus_key}{border_key}{onnx_key}{hq_key}"
        )
        if self._local_id(photo_id):
            folder = self.local_render_dir / photo_id
            return (self.local_dir / f"{photo_id}.jpg", folder / f"{render_key}.png",
                    folder / f"{render_key}.raw")
        return (
            self.original_dir / f"{key}.image",
            self.render_dir / f"{render_key}.png",
            self.render_dir / f"{render_key}.raw",
        )

    async def set_display_options(
        self,
        orientation: str,
        fit_mode: str,
        smart_unused_percent: int,
        dither_strength: int,
        smart_border: str | None = None,
        dither_engine: str | None = None,
    ) -> None:
        if orientation not in {"portrait", "landscape"}:
            raise ValueError("orientation must be portrait or landscape")
        if fit_mode not in {"cover", "contain", "smart"}:
            raise ValueError("fit_mode must be cover, contain or smart")
        if not 0 <= smart_unused_percent <= 40:
            raise ValueError("smart_unused_percent must be between 0 and 40")
        if not 0 <= dither_strength <= 100:
            raise ValueError("dither_strength must be between 0 and 100")
        if smart_border is not None and smart_border not in SMART_BORDER_MODES:
            raise ValueError("smart_border must be white or auto")
        if dither_engine is not None and dither_engine not in {"legacy", "hq"}:
            raise ValueError("dither_engine must be legacy or hq")
        async with self._frame_lock:
            self.settings = replace(
                self.settings,
                orientation=orientation,
                fit_mode=fit_mode,
                smart_unused_percent=smart_unused_percent,
                smart_border=self.settings.smart_border if smart_border is None else smart_border,
                dither=dither_strength > 0,
                dither_strength=dither_strength,
                dither_engine=self.settings.dither_engine if dither_engine is None else dither_engine,
            )
            self.pipeline = ImagePipeline(
                self.settings.dimensions,
                fit_mode=self.settings.fit_mode,
                dither=self.settings.dither,
                dither_strength=self.settings.dither_strength,
                smart_unused_percent=self.settings.smart_unused_percent,
                smart_border=self.settings.smart_border,
                smart_focus_engine=self.settings.smart_focus_engine,
                dither_engine=self.settings.dither_engine,
            )
            self.catalogue.set_state("display_orientation", orientation)
            self.catalogue.set_state("display_fit_mode", fit_mode)
            self.catalogue.set_state(
                "display_smart_unused_percent", str(smart_unused_percent)
            )
            self.catalogue.set_state("display_dither", str(dither_strength > 0).lower())
            self.catalogue.set_state("display_dither_strength", str(dither_strength))
            if dither_engine is not None:
                self.catalogue.set_state("display_dither_engine", dither_engine)
            if smart_border is not None:
                self.catalogue.set_state("display_smart_border", smart_border)

    async def set_focus(
        self, x: float, y: float, *, photo_id: str | None = None,
        crop_scale: float | None = None,
    ) -> tuple[float, float]:
        if not 0.0 <= x <= 1.0 or not 0.0 <= y <= 1.0:
            raise ValueError("focus coordinates must be between 0 and 1")
        if crop_scale is not None and (not photo_id or not MIN_CROP_SCALE <= crop_scale <= MAX_CROP_SCALE):
            raise ValueError("A crop needs a photo ID and a scale between 0.20 and 100")
        async with self._frame_lock:
            if crop_scale is not None and self.settings.fit_mode == "contain":
                raise ValueError("Manual cropping is not available in Whole Image mode")
            photo = self._preview_photo()
            if photo is None or (photo_id is not None and photo.id != photo_id):
                raise LookupError("The previewed photo is no longer selected")
            self.catalogue.set_focus(photo.id, x, y, crop_scale)
            return (x, y)

    async def crop_reference(self, photo_id: str) -> tuple[bytes, tuple[int, int]]:
        async with self._frame_lock:
            photo = self._preview_photo()
            if photo is None or photo.id != photo_id:
                raise LookupError("The previewed photo is no longer selected")
            original, _, _ = self._paths(photo.id)
            if not original.is_file():
                raise LookupError("The original preview photo is unavailable")
        return await asyncio.to_thread(ImagePipeline.crop_reference, original)

    async def clear_focus(self, *, photo_id: str | None = None) -> None:
        async with self._frame_lock:
            photo = self._preview_photo()
            if photo is None or (photo_id is not None and photo.id != photo_id):
                raise LookupError("The previewed photo is no longer selected")
            self.catalogue.clear_focus(photo.id)

    def _cursor_photo(self, key: str) -> StoredPhoto | None:
        photo_id = self.catalogue.get_state(key)
        return self.catalogue.get_photo(photo_id, active_only=True) if photo_id else None

    def _preview_photo(self) -> StoredPhoto | None:
        return (self._cursor_photo("preview_photo_id") or self._cursor_photo(DISPLAYED_PHOTO_KEY)
                or self.catalogue.preview_photo())

    @staticmethod
    def _download_url(source_url: str) -> str:
        if is_icloud_image_url(source_url):
            return source_url  # The signed Apple URL must be kept byte for byte.
        parsed = urlparse(source_url)
        if not is_google_image_url(source_url):
            raise ValueError("Image host is not allowed")
        return source_url if "=" in parsed.path.rsplit("/", 1)[-1] else f"{source_url}=w2400-h2400"

    def _download_sync(self, source_url: str, destination: Path) -> None:
        request = Request(
            self._download_url(source_url),
            headers={"User-Agent": "ePaperPhotoFrame/0.1"},
        )
        temporary = destination.with_suffix(".tmp")
        try:
            opener = open_icloud_image if is_icloud_image_url(source_url) else open_google_image
            with opener(request, timeout=45) as response:
                content_type = response.headers.get("content-type", "")
                if not content_type.startswith("image/"):
                    raise ValueError("Photo download did not return an image")
                total = 0
                with temporary.open("wb") as output:
                    while chunk := response.read(64 * 1024):
                        total += len(chunk)
                        if total > 30 * 1024 * 1024:
                            raise ValueError("Photo exceeds the 30 MiB safety limit")
                        output.write(chunk)
            if total == 0:
                raise ValueError("Photo download was empty")
            temporary.replace(destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    async def _download(self, photo: StoredPhoto, destination: Path) -> None:
        urls = self.catalogue.photo_urls(photo.id) or (photo.source_url,)
        refresh_icloud = False
        for url in urls:
            try:
                await asyncio.to_thread(self._download_sync, url, destination)
                return
            except HTTPError as exc:
                exc.close()
                refresh_icloud |= is_icloud_image_url(url) and exc.code in {401, 403, 404, 410}
            except (OSError, ValueError, GooglePhotosError, ICloudPhotosError):
                continue
        if refresh_icloud:
            # Apple's signed URLs can expire between scheduled synchronizations.
            try:
                await self.sync()
                for url in self.catalogue.photo_urls(photo.id):
                    if url not in urls and is_icloud_image_url(url):
                        await asyncio.to_thread(self._download_sync, url, destination)
                        return
            except HTTPError as exc:
                exc.close()
            except (OSError, ValueError, GooglePhotosError, ICloudPhotosError):
                pass
        raise GooglePhotosError("Photo could not be downloaded from its albums")

    @staticmethod
    def _thumbnail_jpeg(original: Path) -> bytes:
        with Image.open(original) as image:
            thumbnail = ImageOps.exif_transpose(image)
            thumbnail.thumbnail((320, 240), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            thumbnail.convert("RGB").save(buffer, format="JPEG", quality=78)
            return buffer.getvalue()

    async def thumbnail(self, photo_id: str) -> bytes:
        async with self._thumbnail_slots:
            photo = self.catalogue.get_photo(photo_id, active_only=True)
            if photo is None:
                raise LookupError("Das Foto ist nicht mehr im Album.")
            if photo_id not in self._thumbnail_cache:
                original, _, _ = self._paths(photo_id)
                if original.is_file():
                    thumbnail = await asyncio.to_thread(self._thumbnail_jpeg, original)
                else:
                    with TemporaryDirectory(dir=self.settings.data_dir) as temporary:
                        image = Path(temporary) / "original"
                        await self._download(photo, image)
                        thumbnail = await asyncio.to_thread(self._thumbnail_jpeg, image)
                self._thumbnail_cache[photo_id] = thumbnail
            self._thumbnail_cache.move_to_end(photo_id)
            while len(self._thumbnail_cache) > 128:
                self._thumbnail_cache.popitem(last=False)
            return self._thumbnail_cache[photo_id]

    async def _ensure_render(self, photo: StoredPhoto) -> tuple[Path, Path]:
        original, png, raw = self._paths(photo.id)
        if not original.exists():
            await self._download(photo, original)
        if not png.exists():
            if self._local_id(photo.id):
                png.parent.mkdir(parents=True, exist_ok=True)
            focus = self.catalogue.get_framing(photo.id)
            pipeline = ImagePipeline(
                self.settings.dimensions,
                fit_mode=self.settings.fit_mode,
                dither=self.settings.dither,
                dither_strength=self.settings.dither_strength,
                smart_unused_percent=self.settings.smart_unused_percent,
                smart_border=self.settings.smart_border,
                smart_focus_engine=self.settings.smart_focus_engine,
                dither_engine=self.settings.dither_engine,
                focus_point=focus[:2] if focus is not None else None,
                crop_scale=focus[2] if focus is not None else None,
            )
            await asyncio.to_thread(pipeline.render_png, original.read_bytes(), png)
        if not raw.exists():
            await asyncio.to_thread(self.pipeline.png_to_raw, png, raw)
        if self._local_id(photo.id):
            # Bound the rendered cache separately from the user-selected originals quota.
            await asyncio.to_thread(self._trim_local_renders, png, raw)
        return png, raw

    def _trim_local_renders(self, png: Path, raw: Path) -> None:
        files = [(p, p.stat()) for p in self.local_render_dir.glob("*/*") if p.is_file()]
        count = sum(stat.st_size for _, stat in files)
        for path, stat in sorted(files, key=lambda entry: entry[1].st_mtime):
            if count <= 32 * MIB:
                break
            if path not in (png, raw):
                path.unlink(missing_ok=True)
                count -= stat.st_size

    def _first_album_url(self, override: str | None) -> str:
        return self.settings.album_url if override is None else override

    async def sync(self) -> dict[str, object]:
        async with self._sync_lock:
            first_override = self.catalogue.get_state(FIRST_ALBUM_URL_KEY)
            urls = {
                1: self._first_album_url(first_override),
                2: self.catalogue.get_state(SECOND_ALBUM_URL_KEY),
            }

            async def fetch(slot: int) -> AlbumSnapshot:
                legacy = self.source if slot == 1 and first_override is None else None
                source = legacy or public_album_source(urls[slot] or "")
                if source is None:
                    raise AlbumLinkValidationError("Unbekannter Albumlink.")
                return await self._read_album(source)

            slots = tuple(slot for slot, url in urls.items() if url)
            if not slots:
                return self.status()
            results = await asyncio.gather(*(fetch(slot) for slot in slots), return_exceptions=True)
            snapshots: dict[int, AlbumSnapshot] = {}
            failures: set[int] = set()
            for slot, result in zip(slots, results, strict=True):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, Exception):
                    failures.add(slot)
                else:
                    snapshots[slot] = result
            self.catalogue.sync_albums(snapshots, failures)
            if not snapshots:
                raise GooglePhotosError("Keine Alben synchronisiert. Vorhandene Fotos bleiben erhalten.")
            return self.status()

    @staticmethod
    async def _read_album(source: PhotoSource) -> AlbumSnapshot:
        snapshot = await source.fetch()
        if not snapshot.photos:
            raise GooglePhotosError("Album contains no readable photos")
        return snapshot

    async def save_album_link(self, slot: Literal[1, 2], url: str) -> dict[str, object]:
        url = url.strip()
        source = public_album_source(url) if len(url) <= 2048 else None
        if source is None:
            raise AlbumLinkValidationError(
                "Bitte einen Google-Fotos-Link oder einen iCloud-Link eines öffentlich geteilten Albums eingeben."
            )
        async with self._sync_lock:
            if slot == 1:
                other_url = self.catalogue.get_state(SECOND_ALBUM_URL_KEY)
                other_album_id = self.catalogue.get_state("second_album_id")
            else:
                other_url = self._first_album_url(self.catalogue.get_state(FIRST_ALBUM_URL_KEY))
                other_album_id = self.catalogue.get_state("album_id")
            duplicate = "Dieses Album ist bereits im anderen Feld eingerichtet."
            if url == other_url:
                raise AlbumLinkValidationError(duplicate)
            snapshot = await self._read_album(source)
            if other_url and snapshot.id == other_album_id:
                raise AlbumLinkValidationError(duplicate)
            # Link and valid snapshot must be committed in the same transaction.
            self.catalogue.sync_albums(
                {slot: snapshot}, set(),
                first_url=url if slot == 1 else None,
                second_url=url if slot == 2 else None,
            )
            return self.status()

    async def remove_album(self, slot: Literal[1, 2]) -> dict[str, object]:
        async with self._sync_lock:
            self.catalogue.remove_album(slot)
            return self.status()

    async def preview_frame(self, mode: str | None = None) -> tuple[StoredPhoto, Path, Path]:
        async with self._frame_lock:
            photo = self._preview_photo()
            if mode:
                photo = self.catalogue.browse_photo(photo.id if photo else None, mode)
            if photo is None:
                raise LookupError("No cached photo is available")
            png, raw = await self._ensure_render(photo)
            if mode:
                self.catalogue.set_state("preview_photo_id", photo.id)
            return photo, png, raw

    async def select_preview(self, photo_id: str) -> str:
        async with self._frame_lock:
            photo = self.catalogue.get_photo(photo_id, active_only=True)
            if photo is None:
                raise LookupError("Das Foto ist nicht mehr im Album.")
            await self._ensure_render(photo)
            self.catalogue.set_state("preview_photo_id", photo.id)
            return photo.id

    async def slideshow_preview(self, slot: str, expected_photo_id: str) -> Path:
        async with self._frame_lock:
            photo_id = self.catalogue.slideshow()[f"{slot}_photo_id"]
            if photo_id != expected_photo_id:
                raise LookupError("The slideshow has changed")
            photo = self.catalogue.get_photo(expected_photo_id)
            if photo is None:
                raise LookupError("No photo is available")
            if self.catalogue.get_photo(photo.id, active_only=True) is None:
                # A removed photo can still be on the hardware, but don't
                # download it again just to show a dashboard thumbnail.
                _, png, _ = self._paths(photo.id)
                if png.exists():
                    return png
                raise LookupError("The last displayed photo is unavailable")
            png, _ = await self._ensure_render(photo)
            return png

    async def device_frame(self, *, advance: bool, raw: bool, simulator: bool) -> tuple[str, Path]:
        async with self._frame_lock:
            if simulator:
                photo = self._cursor_photo("simulator_photo_id")
                if advance or photo is None:
                    photo = self.catalogue.browse_photo(photo.id if photo else None, "next")
                if photo is None:
                    raise LookupError("No cached photo is available")
                png, packed = await self._ensure_render(photo)
                self.catalogue.set_state("simulator_photo_id", photo.id)
                return photo.id, packed if raw else png

            for _ in range(3):
                plan = self.catalogue.slideshow()
                if not advance and plan["next_mode"] == "automatic":
                    photo = (self._cursor_photo(DISPLAYED_PHOTO_KEY)
                             or self._cursor_photo("current_photo_id"))
                    if photo is not None:
                        png, packed = await self._ensure_render(photo)
                        if self.catalogue.queued_photo() is None:
                            return photo.id, packed if raw else png
                        continue
                photo_id, delivery = plan["next_photo_id"], plan["delivery_id"]
                photo = self.catalogue.get_photo(photo_id, active_only=True) if photo_id else None
                if photo is None or not delivery:
                    raise LookupError("No cached photo is available")
                png, packed = await self._ensure_render(photo)
                if self.catalogue.issue_photo(photo.id, delivery, str(plan["next_mode"])):
                    return delivery, packed if raw else png
            raise LookupError("The slideshow changed; retry the request")

    def status(self) -> dict[str, object]:
        status = self.catalogue.status(first_configured_in_app=bool(self.settings.album_url))
        preview = self._preview_photo()
        status.update(
            {
                "display_model": self.settings.display_model,
                "orientation": self.settings.orientation,
                "width": self.settings.dimensions[0],
                "height": self.settings.dimensions[1],
                "fit_mode": self.settings.fit_mode,
                "smart_unused_percent": self.settings.smart_unused_percent,
                "smart_border": self.settings.smart_border,
                "dither": self.settings.dither,
                "dither_strength": self.settings.dither_strength,
                "dither_engine": self.settings.dither_engine,
                "focus_point": (
                    self.catalogue.get_focus(preview.id) if preview else None
                ),
            }
        )
        return status

    def record_device_report(self, report: dict[str, object]) -> dict[str, object]:
        return self.catalogue.record_device_report(
            device_id=str(report["device_id"]),
            firmware_version=(
                str(report["firmware_version"])
                if report.get("firmware_version") is not None
                else None
            ),
            status=str(report["status"]),
            frame_id=(
                str(report["frame_id"]) if report.get("frame_id") is not None else None
            ),
            battery_percent=(
                int(report["battery_percent"])
                if report.get("battery_percent") is not None
                else None
            ),
            battery_mv=report.get("battery_mv"),
            wifi_rssi=(
                int(report["wifi_rssi"])
                if report.get("wifi_rssi") is not None
                else None
            ),
            cycle_ms=(
                int(report["cycle_ms"]) if report.get("cycle_ms") is not None else None
            ),
            detail=str(report["detail"]) if report.get("detail") is not None else None,
            wake_interval_seconds=self.settings.frame_interval_hours * 3600,
        )

    async def background_sync(self) -> None:
        while True:
            try:
                await self.sync()
            except Exception:
                pass
            await asyncio.sleep(self.settings.album_poll_hours * 3600)
