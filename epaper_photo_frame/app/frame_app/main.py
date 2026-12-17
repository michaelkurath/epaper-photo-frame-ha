from __future__ import annotations

import asyncio
import hmac
import json
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from frame_app.config import DISPLAY_MODEL_7_3, Settings
from frame_app.device_protocol import device_config_payload
from frame_app.local_photos import INVITE_KEY, MAX_LIMIT_MIB, MAX_UPLOAD
from frame_app.image_pipeline import ImagePipeline, SMART_BORDER_MODES, MAX_CROP_SCALE, MIN_CROP_SCALE
from frame_app.ota import (
    MAX_IMAGE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_BYTES,
    NO_STORE,
    OtaPackageError,
    OtaStore,
    PACKAGE_MEDIA_TYPE,
)
from frame_app.service import FrameService, AlbumLinkValidationError, public_album_source
from frame_app.sources.google_photos import GooglePhotosError
from frame_app.sources.icloud import ICloudPhotosError
from frame_app.storage import Catalogue


service: FrameService | None = None


class DisplayOptions(BaseModel):
    orientation: str
    fit_mode: str
    smart_unused_percent: int = Field(default=15, ge=0, le=40)
    smart_border: Literal["white", "auto"] | None = None
    dither_strength: int = Field(default=50, ge=0, le=100)


SCHEDULE_STATE_KEY = "dashboard_frame_schedule"
CLOCK_PATTERN = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"


class ScheduleOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame_interval_hours: int = Field(strict=True, ge=1, le=168)
    night_start: str = Field(pattern=CLOCK_PATTERN)
    night_end: str = Field(pattern=CLOCK_PATTERN)


def _schedule_fields(settings: Settings) -> dict[str, int | str]:
    return {
        "frame_interval_hours": settings.frame_interval_hours,
        "night_start": settings.night_start,
        "night_end": settings.night_end,
    }


def _saved_schedule(catalogue: Catalogue) -> ScheduleOptions | None:
    serialized = catalogue.get_state(SCHEDULE_STATE_KEY)
    if not serialized:
        return None
    try:
        return ScheduleOptions.model_validate_json(serialized)
    except ValidationError:
        return None


def _schedule_response(current: FrameService) -> dict[str, object]:
    return {
        **_schedule_fields(current.settings),
        "uses_dashboard_settings": _saved_schedule(current.catalogue) is not None,
    }


class QueuedPhotoOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    photo_id: str = Field(min_length=1, max_length=256)


class PhotoOrderOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    photo_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(max_length=500)
    expected_photo_ids: list[Annotated[str, Field(min_length=1, max_length=256)]] | None = Field(default=None, max_length=500)


class FavoriteOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    favorite: bool = Field(strict=True)


class FocusOptions(BaseModel):
    x: float
    y: float
    crop_scale: float | None = Field(default=None, ge=MIN_CROP_SCALE, le=MAX_CROP_SCALE)
    photo_id: str | None = Field(default=None, min_length=1, max_length=256)


class DeviceReport(BaseModel):
    device_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    firmware_version: str | None = Field(default=None, max_length=64)
    status: Literal["awake", "displayed", "sleeping", "error"]
    frame_id: str | None = Field(default=None, max_length=256)
    battery_percent: int | None = Field(default=None, ge=0, le=100)
    battery_mv: int | None = Field(default=None, strict=True, ge=2500, le=4350)
    wifi_rssi: int | None = Field(default=None, ge=-120, le=0)
    cycle_ms: int | None = Field(default=None, ge=0, le=3_600_000)
    detail: str | None = Field(default=None, max_length=256)


def _service() -> FrameService:
    if service is None:
        raise HTTPException(status_code=503, detail="Service is starting")
    return service


def _device_auth(
    authorization: str | None = Header(default=None),
    current: FrameService = Depends(_service),
) -> FrameService:
    prefix = "Bearer "
    supplied = authorization[len(prefix) :] if authorization and authorization.startswith(prefix) else ""
    if not supplied or not hmac.compare_digest(supplied, current.settings.api_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid device token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return current


@asynccontextmanager
async def lifespan(app: FastAPI):
    global service
    settings = Settings.load()
    catalogue = Catalogue(settings.data_dir / "catalogue.sqlite3")
    app.state.default_schedule = _schedule_fields(settings)
    schedule = _saved_schedule(catalogue)
    if schedule is not None:
        settings = replace(settings, **schedule.model_dump())
    orientation = catalogue.get_state("display_orientation") or settings.orientation
    fit_mode = catalogue.get_state("display_fit_mode") or settings.fit_mode
    stored_unused = catalogue.get_state("display_smart_unused_percent")
    try:
        smart_unused_percent = int(stored_unused) if stored_unused is not None else settings.smart_unused_percent
    except ValueError:
        smart_unused_percent = settings.smart_unused_percent
    if not 0 <= smart_unused_percent <= 40:
        smart_unused_percent = settings.smart_unused_percent
    stored_border = catalogue.get_state("display_smart_border")
    smart_border = stored_border if stored_border in SMART_BORDER_MODES else settings.smart_border
    stored_dither = catalogue.get_state("display_dither")
    dither = (
        stored_dither.lower() in {"1", "true", "yes", "on"}
        if stored_dither is not None
        else settings.dither
    )
    stored_strength = catalogue.get_state("display_dither_strength")
    try:
        dither_strength = (
            int(stored_strength) if stored_strength is not None else settings.dither_strength
        )
    except ValueError:
        dither_strength = settings.dither_strength
    if not 0 <= dither_strength <= 100:
        dither_strength = settings.dither_strength
    if not dither:
        dither_strength = 0
    settings = replace(
        settings,
        orientation=orientation,
        fit_mode=fit_mode,
        smart_unused_percent=smart_unused_percent,
        smart_border=smart_border,
        dither=dither,
        dither_strength=dither_strength,
    )
    source = public_album_source(settings.album_url)
    pipeline = ImagePipeline(
        settings.dimensions,
        fit_mode=settings.fit_mode,
        dither=settings.dither,
        dither_strength=settings.dither_strength,
        smart_unused_percent=settings.smart_unused_percent,
        smart_border=settings.smart_border,
    )
    service = FrameService(settings, source, catalogue, pipeline)
    task = asyncio.create_task(service.background_sync())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        service = None


app = FastAPI(
    title="Forma Dashboard",
    version="0.6.22",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard() -> str:
    template = Path(__file__).parent / "static" / "index.html"
    return template.read_text(encoding="utf-8")


@app.get("/forma-logo.png", include_in_schema=False)
async def dashboard_logo() -> FileResponse:
    return FileResponse(
        Path(__file__).parent / "static" / "forma-logo.png",
        media_type="image/png",
    )


@app.get("/api/frame-status")
async def real_frame_status(current: FrameService = Depends(_service)) -> dict[str, object]:
    # Ingress-only dashboard; the device listener does not forward this route.
    devices = [device for device in current.catalogue.devices()
               if device["device_id"] != "browser-simulator"]
    return {"server_time": int(time.time()), "devices": devices}


@app.get("/api/status")
async def app_status(current: FrameService = Depends(_service)) -> dict[str, object]:
    return current.status()


# These routes are for the Home Assistant Ingress dashboard. The nginx
# device listener only forwards /api/device/ and /health, not /api/schedule.
@app.get("/api/schedule")
async def get_schedule(current: FrameService = Depends(_service)) -> dict[str, object]:
    return _schedule_response(current)


@app.put("/api/schedule")
async def save_schedule(
    options: ScheduleOptions, current: FrameService = Depends(_service)
) -> dict[str, object]:
    updated_settings = replace(current.settings, **options.model_dump())
    # Commit all three values in one row before publishing the new schedule.
    current.catalogue.set_state(SCHEDULE_STATE_KEY, options.model_dump_json())
    current.settings = updated_settings
    return _schedule_response(current)


@app.delete("/api/schedule")
async def reset_schedule(
    request: Request, current: FrameService = Depends(_service)
) -> dict[str, object]:
    updated_settings = replace(current.settings, **request.app.state.default_schedule)
    current.catalogue.set_state(SCHEDULE_STATE_KEY, "")
    current.settings = updated_settings
    return _schedule_response(current)


@app.post("/api/sync")
async def sync_now(current: FrameService = Depends(_service)) -> JSONResponse:
    try:
        result = await current.sync()
        return JSONResponse(result)
    except GooglePhotosError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# Only authenticated Home Assistant Ingress can configure albums.
# Share links are write-only; status responses expose no share keys or URLs.
@app.put("/api/albums/{slot}")
async def save_album_link(
    slot: Literal["first", "second"],
    current: FrameService = Depends(_service),
    payload: object = Body(...),
) -> dict[str, object]:
    if not isinstance(payload, dict) or set(payload) != {"url"} or not isinstance(payload["url"], str):
        raise HTTPException(status_code=422, detail="Bitte einen Freigabelink von Google Fotos oder iCloud eingeben.")
    try:
        return await current.save_album_link(1 if slot == "first" else 2, payload["url"])
    except AlbumLinkValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ICloudPhotosError as exc:
        # Fixed, non-sensitive messages only. Never echo the provider exception:
        # it may contain a share URL, a signed download URL or response data.
        hint = {
            "access": "Apple hat keinen anonymen Zugriff auf das Album bestätigt. Prüfe den Link in einem privaten Browserfenster ohne Apple-Anmeldung.",
            "empty": "iCloud liefert keine Fotos. Prüfe, ob mindestens ein Foto im geteilten Album ist.",
            "network": "Home Assistant konnte keine Verbindung zu iCloud herstellen. Prüfe Internetzugang und DNS des Home-Assistant-Hosts.",
            "timeout": "Apple hat nicht rechtzeitig geantwortet. Versuche es später erneut.",
            "unavailable": "iCloud ist vorübergehend nicht erreichbar oder begrenzt die Anfragen. Versuche es später erneut.",
        }.get(exc.reason, "iCloud hat ein nicht lesbares Albumformat geliefert.")
        raise HTTPException(status_code=502, detail=(
            hint + " Der bisherige Link und seine Fotos bleiben unverändert."
        )) from None
    except GooglePhotosError as exc:
        raise HTTPException(
            status_code=502,
            detail="Album nicht lesbar. Der bisherige Link und seine Fotos bleiben unverändert.",
        ) from exc


@app.delete("/api/albums/{slot}")
async def remove_album_link(
    slot: Literal["first", "second"],
    current: FrameService = Depends(_service),
) -> dict[str, object]:
    return await current.remove_album(1 if slot == "first" else 2)


class LocalLimitOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit_mib: int = Field(strict=True, ge=1, le=MAX_LIMIT_MIB)


class LocalInviteOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(max_length=300)


@app.get("/api/local-photos")
async def local_photo_status(current: FrameService = Depends(_service)):
    return JSONResponse(current.local_photo_status(), headers={"Cache-Control": "no-store"})


@app.patch("/api/local-photos")
async def local_photo_limit(options: LocalLimitOptions, current: FrameService = Depends(_service)):
    try:
        return current.set_local_limit(options.limit_mib)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from None


@app.post("/api/local-photos/invite")
async def local_photo_invite(options: LocalInviteOptions, current: FrameService = Depends(_service)):
    try:
        result = current.create_local_invite(options.base_url)
        return JSONResponse(result, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    except ValueError:
        raise HTTPException(422, detail="Bitte die lokale Adresse von Home Assistant mit Forma-Port eingeben.") from None


@app.delete("/api/local-photos/invite")
async def local_photo_revoke(current: FrameService = Depends(_service)):
    current.catalogue.set_state(INVITE_KEY, "")
    return current.local_photo_status()


async def _upload_local_photo(request: Request, current: FrameService, authorization: str | None = None):
    if current.local_upload_lock.locked():
        raise HTTPException(429, detail="Ein anderer Upload läuft. Bitte erneut versuchen.")
    async with current.local_upload_lock:
        count = 0
        body = bytearray()
        async for chunk in request.stream():
            count += len(chunk)
            if count > MAX_UPLOAD:
                raise HTTPException(413, detail="Das Foto darf höchstens 12 MiB gross sein.")
            body.extend(chunk)
        try:
            return await current.save_local_photo(bytes(body), authorization=authorization)
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from None
        except PermissionError:
            raise HTTPException(401, detail="Dieser Upload-Link ist nicht mehr gültig.") from None
        except OverflowError:
            raise HTTPException(507, detail="Der Fotospeicher ist voll. Bitte Fotos löschen oder das Limit erhöhen.") from None
        except OSError:
            raise HTTPException(507, detail="Das Foto konnte nicht auf dem Pi gespeichert werden.") from None


@app.post("/api/local-photos", status_code=201)
async def local_photo_upload(request: Request, current: FrameService = Depends(_service)):
    return await _upload_local_photo(request, current)


@app.delete("/api/local-photos/{photo_id}")
async def local_photo_delete(photo_id: str, current: FrameService = Depends(_service)):
    if not await current.delete_local_photo(photo_id):
        raise HTTPException(404, detail="Dieses Foto ist nicht im lokalen Speicher.")
    return current.local_photo_status()


@app.get("/family-upload", response_class=HTMLResponse, include_in_schema=False)
async def family_upload_page():
    # No catalogue or settings are exposed on the family listener.
    template = Path(__file__).parent / "static" / "family_upload.html"
    return HTMLResponse(template.read_text(encoding="utf-8"), headers={
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    })


@app.post("/api/family-upload", status_code=201, include_in_schema=False)
async def family_upload(request: Request, authorization: str | None = Header(default=None),
                        current: FrameService = Depends(_service)):
    if not current.authorize_family_upload(authorization):
        raise HTTPException(401, detail="Dieser Upload-Link ist ungültig oder deaktiviert.")
    return await _upload_local_photo(request, current, authorization)


@app.get("/api/photo-queue")
async def get_photo_queue(current: FrameService = Depends(_service)) -> dict[str, str | None]:
    pending = current.catalogue.queued_photo()
    return {"photo_id": pending["photo_id"] if pending is not None else None}


@app.put("/api/photo-queue")
async def save_photo_queue(
    options: QueuedPhotoOptions, current: FrameService = Depends(_service)
) -> dict[str, str | None]:
    try:
        current.catalogue.queue_photo(options.photo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"photo_id": options.photo_id}


@app.delete("/api/photo-queue")
async def cancel_photo_queue(current: FrameService = Depends(_service)) -> dict[str, str | None]:
    current.catalogue.cancel_queued_photo()
    return {"photo_id": None}


@app.get("/api/photos")
async def photo_page(
    offset: int = Query(0, ge=0, le=2_147_483_647), limit: int = Query(60, ge=1, le=100),
    favorites_only: bool = False, current: FrameService = Depends(_service),
) -> dict[str, object]:
    return current.catalogue.photo_page(offset, limit, favorites_only)


@app.get("/api/photos/{photo_id}/thumbnail.jpg")
async def photo_thumbnail(photo_id: str, current: FrameService = Depends(_service)) -> Response:
    try:
        jpg = await current.thumbnail(photo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ValueError, GooglePhotosError) as exc:
        raise HTTPException(status_code=502, detail="Vorschaubild nicht verfügbar.") from exc
    return Response(jpg, media_type="image/jpeg", headers={
        "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
    })


@app.put("/api/photos/{photo_id}/favorite")
async def set_favorite(
    photo_id: str, options: FavoriteOptions, current: FrameService = Depends(_service),
) -> dict[str, str | bool]:
    try:
        current.catalogue.set_favorite(photo_id, options.favorite)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"photo_id": photo_id, "favorite": options.favorite}


@app.get("/api/photo-queue/order")
async def get_queue_order(current: FrameService = Depends(_service)) -> dict[str, list[str]]:
    return {"photo_ids": current.catalogue.queue_order()}


@app.put("/api/photo-queue/order")
async def set_queue_order(
    options: PhotoOrderOptions, current: FrameService = Depends(_service),
) -> dict[str, list[str]]:
    try:
        if not current.catalogue.set_queue_order(options.photo_ids, expected=options.expected_photo_ids):
            raise HTTPException(status_code=409, detail="Die Warteschlange hat sich geändert.")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"photo_ids": options.photo_ids}


@app.get("/api/slideshow")
async def slideshow(current: FrameService = Depends(_service)) -> dict[str, str | None]:
    plan = current.catalogue.slideshow()
    return {key: plan[key] for key in ("current_photo_id", "next_photo_id", "next_mode")}


@app.get("/api/slideshow/{slot}.png", response_class=FileResponse)
async def slideshow_image(
    slot: Literal["current", "next"], photo_id: str,
    current: FrameService = Depends(_service),
) -> FileResponse:
    try:
        png = await current.slideshow_preview(slot, photo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Slideshow preview unavailable") from exc
    return FileResponse(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/api/preview.png", response_class=FileResponse)
async def preview(current: FrameService = Depends(_service)) -> FileResponse:
    try:
        photo, png, _ = await current.preview_frame()
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"{type(exc).__name__}: frame processing failed"
        ) from exc
    headers = {"X-Frame-Id": photo.id, "Cache-Control": "no-store"}
    if mapping := ImagePipeline.preview_mapping(png):
        headers["X-Frame-Map"] = mapping
    if framing := current.catalogue.get_framing(photo.id):
        headers["X-Frame-Focus"] = json.dumps(framing[:2], separators=(",", ":"))
        if framing[2] is not None:
            headers["X-Frame-Crop-Scale"] = str(framing[2])
    return FileResponse(png, media_type="image/png", headers=headers)


@app.get("/api/frame/crop-source.jpg")
async def crop_reference(photo_id: str, current: FrameService = Depends(_service)) -> Response:
    try:
        jpg, (width, height) = await current.crop_reference(photo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Crop source unavailable") from exc
    return Response(jpg, media_type="image/jpeg", headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Source-Size": f"{width},{height}",
    })


async def _select_preview(mode: str, current: FrameService) -> dict[str, str]:
    try:
        photo, _, _ = await current.preview_frame(mode)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"{type(exc).__name__}: frame processing failed"
        ) from exc
    return {"photo_id": photo.id}


@app.post("/api/frame/previous")
async def previous_preview(current: FrameService = Depends(_service)) -> dict[str, str]:
    return await _select_preview("previous", current)


@app.post("/api/frame/next")
async def next_preview(current: FrameService = Depends(_service)) -> dict[str, str]:
    return await _select_preview("next", current)


@app.post("/api/frame/select")
async def select_preview(
    options: QueuedPhotoOptions, current: FrameService = Depends(_service),
) -> dict[str, str]:
    try:
        return {"photo_id": await current.select_preview(options.photo_id)}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ValueError, GooglePhotosError) as exc:
        raise HTTPException(status_code=502, detail="Foto konnte nicht geladen werden.") from exc


@app.post("/api/frame/random")
async def random_preview(current: FrameService = Depends(_service)) -> dict[str, str]:
    return await _select_preview("random", current)


@app.post("/api/display")
async def display_options(
    options: DisplayOptions, current: FrameService = Depends(_service)
) -> dict[str, object]:
    try:
        await current.set_display_options(
            options.orientation,
            options.fit_mode,
            options.smart_unused_percent,
            options.dither_strength,
            options.smart_border,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return current.status()


@app.post("/api/frame/focus")
async def set_frame_focus(
    options: FocusOptions, current: FrameService = Depends(_service)
) -> dict[str, object]:
    try:
        focus = await current.set_focus(
            options.x, options.y, photo_id=options.photo_id, crop_scale=options.crop_scale
        )
    except (LookupError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"focus_point": focus}


@app.delete("/api/frame/focus")
async def clear_frame_focus(
    photo_id: str | None = None, current: FrameService = Depends(_service),
) -> dict[str, object]:
    try:
        await current.clear_focus(photo_id=photo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"focus_point": None}


# Admin routes are outside /api/device/ and reachable only through HA Ingress.
# A non-simple custom header also prevents browser cross-origin form writes.
def _ota_admin_request(request: Request) -> None:
    if request.headers.get("X-Forma-OTA") != "1":
        raise HTTPException(status_code=403, detail="Update nur über das Forma-Dashboard.")


@app.get("/api/firmware-update/staged", include_in_schema=False)
async def staged_firmware(current: FrameService = Depends(_service)) -> JSONResponse:
    store = OtaStore(current.settings)
    staged = store.read()
    return JSONResponse(
        {
            "supported": current.settings.display_model == DISPLAY_MODEL_7_3,
            "enabled": store.public_key is not None,
            "staged": {"version": staged.manifest.version, "size": staged.manifest.size} if staged else None,
            "max_image_bytes": MAX_IMAGE_BYTES,
            "max_manifest_bytes": MAX_MANIFEST_BYTES,
        },
        headers=NO_STORE,
    )


@app.put("/api/firmware-update/staged", include_in_schema=False)
async def stage_firmware(request: Request, current: FrameService = Depends(_service)) -> JSONResponse:
    _ota_admin_request(request)
    store = OtaStore(current.settings)
    if store.public_key is None:
        raise HTTPException(status_code=409, detail="Der EE04-OTA-Pilot ist nicht eingerichtet.")
    if request.headers.get("Content-Type") != PACKAGE_MEDIA_TYPE:
        raise HTTPException(status_code=415, detail="Ungültiges Update-Format.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_PACKAGE_BYTES:
            raise HTTPException(status_code=413, detail="Das Updatepaket ist zu gross.")
        body.extend(chunk)
    try:
        manifest = store.stage(bytes(body))
    except OtaPackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Updatepaket konnte nicht gespeichert werden.") from exc
    return JSONResponse({"version": manifest.version, "size": manifest.size}, headers=NO_STORE)


@app.delete("/api/firmware-update/staged", include_in_schema=False)
async def cancel_staged_firmware(request: Request, current: FrameService = Depends(_service)) -> Response:
    _ota_admin_request(request)
    if current.settings.display_model != DISPLAY_MODEL_7_3:
        raise HTTPException(status_code=404, detail="Nur für Forma 7.3 verfügbar.")
    try:
        OtaStore(current.settings).cancel()
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Updatefreigabe konnte nicht entfernt werden.") from exc
    return Response(status_code=204, headers=NO_STORE)


@app.get("/api/device/ota/manifest", include_in_schema=False)
async def device_ota_manifest(current: FrameService = Depends(_device_auth)) -> Response:
    staged = OtaStore(current.settings).read()
    if staged is None:
        return Response(status_code=204, headers=NO_STORE)
    return JSONResponse(staged.manifest.model_dump(), headers=NO_STORE)


@app.get("/api/device/ota/image/{digest}", include_in_schema=False)
async def device_ota_image(digest: str, current: FrameService = Depends(_device_auth)) -> Response:
    staged = OtaStore(current.settings).read()
    if staged is None or not hmac.compare_digest(digest.encode(), staged.manifest.sha256.encode()):
        return Response(status_code=404, headers=NO_STORE)
    return Response(staged.image, media_type="application/octet-stream", headers=NO_STORE)


@app.get("/api/device/config")
async def device_config(current: FrameService = Depends(_device_auth)) -> dict[str, object]:
    return device_config_payload(current.settings)


@app.post("/api/device/report")
async def device_report(
    report: DeviceReport, request: Request, current: FrameService = Depends(_device_auth)
) -> dict[str, object]:
    data = report.model_dump()
    if request.headers.get("X-Frame-Simulator") == "1":
        data["device_id"] = "browser-simulator"
    return current.record_device_report(data)


async def _frame_response(
    current: FrameService, *, advance: bool, raw: bool, simulator: bool = False
) -> FileResponse:
    try:
        frame_id, selected = await current.device_frame(advance=advance, raw=raw, simulator=simulator)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    media_type = "application/octet-stream" if raw else "image/png"
    return FileResponse(
        selected,
        media_type=media_type,
        headers={
            "X-Frame-Id": frame_id,
            "X-Frame-Width": str(current.settings.dimensions[0]),
            "X-Frame-Height": str(current.settings.dimensions[1]),
            "X-Frame-Bytes": str(selected.stat().st_size),
            "ETag": f'"{frame_id}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/device/current.png", response_class=FileResponse)
async def device_current_png(request: Request, current: FrameService = Depends(_device_auth)) -> FileResponse:
    return await _frame_response(current, advance=False, raw=False,
                                 simulator=request.headers.get("X-Frame-Simulator") == "1")


@app.get("/api/device/current.raw", response_class=FileResponse)
async def device_current_raw(
    request: Request, current: FrameService = Depends(_device_auth)
) -> FileResponse:
    return await _frame_response(
        current, advance=False, raw=True,
        simulator=request.headers.get("X-Frame-Simulator") == "1",
    )


@app.post("/api/device/next.png", response_class=FileResponse)
async def device_next_png(request: Request, current: FrameService = Depends(_device_auth)) -> FileResponse:
    return await _frame_response(current, advance=True, raw=False,
                                 simulator=request.headers.get("X-Frame-Simulator") == "1")


@app.post("/api/device/next.raw", response_class=FileResponse)
async def device_next_raw(
    request: Request, current: FrameService = Depends(_device_auth)
) -> FileResponse:
    return await _frame_response(
        current, advance=True, raw=True,
        simulator=request.headers.get("X-Frame-Simulator") == "1",
    )
