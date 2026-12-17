"""Anonymous, read-only web access to newer iCloud Shared Album links."""

from __future__ import annotations

import asyncio
import json
import re
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request

from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.sources.google_photos import _allowed_https_url
from frame_app.sources.icloud import ICloudPhotosError, ICloudPublicAlbum, is_icloud_image_url


class ICloudCloudKitAlbum:
    _path = re.compile(r"/shared/album/([A-Za-z0-9_-]{10,128})/?")
    _database = "/database/1/com.apple.photos.cloud/production"
    _resolve_host = "ckdatabasews.icloud.com"
    _partition = re.compile(r"(?:p[0-9]{1,3}-)?ckdatabasews\.icloud\.com")
    _image_fields = ("resJPEGMedRes", "resJPEGLargeRes", "resJPEGFullRes",
                     "resOriginalRes", "resJPEGThumbRes")
    _usable_original_types = {"public.jpeg", "public.png", "org.webmproject.webp",
                              "image/jpeg", "image/png", "image/webp"}
    _max_original_bytes = 30 * 1024 * 1024
    _video_types = {"public.movie", "public.video", "public.mpeg-4", "com.apple.quicktime-movie",
                    "com.apple.m4v-video"}

    def __init__(self, url: str) -> None:
        if not self.is_share_url(url):
            raise ICloudPhotosError("Not an iCloud Shared Album link")
        self.key = self._path.fullmatch(urlparse(url).path)[1]

    @classmethod
    def is_share_url(cls, url: str) -> bool:
        return (_allowed_https_url(url, lambda host: host == "photos.icloud.com")
                and cls._path.fullmatch(urlparse(url).path) is not None)

    @staticmethod
    def _post(url: str, body: dict) -> dict:
        request = Request(url, data=json.dumps(body).encode(), headers={
            "Content-Type": "text/plain", "Origin": "https://www.icloud.com",
            "User-Agent": "ePaperPhotoFrame/0.1",
        })
        try:
            with ICloudPublicAlbum._open(request) as response:  # no redirect of credentials
                return ICloudPublicAlbum._decode(response)
        except HTTPError as exc:
            with exc:
                raise ICloudPhotosError.from_http(exc.code) from None
        except (OSError, HTTPException, ValueError) as exc:
            raise ICloudPhotosError.from_transport(exc) from None

    def _resolve(self) -> tuple[str, str, dict]:
        query = urlencode({"remapEnums": "true", "sharing_url_key": self.key})
        data = self._post(f"https://{self._resolve_host}{self._database}/public/records/resolve?{query}",
                          {"shortGUIDs": [{"value": self.key}]})
        results = data.get("results")
        if not isinstance(results, list) or not results or not isinstance(results[0], dict):
            raise ICloudPhotosError("iCloud album has no anonymous access", reason="access")
        access, zone = results[0].get("anonymousPublicAccess"), results[0].get("zoneID")
        if not isinstance(access, dict) or not isinstance(zone, dict) or not zone:
            raise ICloudPhotosError("iCloud album has no anonymous access", reason="access")
        token, partition = access.get("token"), access.get("databasePartition")
        if (not isinstance(token, str) or not token or len(token) > 8192
                or not isinstance(partition, str)
                or not _allowed_https_url(partition, lambda host: self._partition.fullmatch(host) is not None)):
            raise ICloudPhotosError("iCloud returned an invalid album partition")
        return urlparse(partition).hostname, token, zone

    def _read_records(self, host: str, token: str, zone: dict, *, changes: bool) -> dict:
        query = urlencode({"remapEnums": "true", "sharing_url_key": self.key,
                           "publicAccessAuthToken": token})
        route = "changes/zone" if changes else "records/query"
        url = f"https://{host}{self._database}/shared/{route}?{query}"
        records, seen_cursors = {}, set()
        cursor, start = None, 0
        for _ in range(100):
            if changes:
                request = {"zoneID": zone, "desiredRecordTypes": ["CPLAsset", "CPLMaster"],
                           "resultsLimit": 200}
                if cursor:
                    request["syncToken"] = cursor
                result = self._post(url, {"zones": [request]})
                zones = result.get("zones")
                if not isinstance(zones, list) or len(zones) != 1 or not isinstance(zones[0], dict):
                    raise ICloudPhotosError("CloudKit returned an invalid album zone")
                page = zones[0]
            else:
                page = self._post(url, {"zoneID": zone, "resultsLimit": 100, "query": {
                    "recordType": "CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted",
                    "filterBy": [
                        {"fieldName": "startRank", "comparator": "EQUALS",
                         "fieldValue": {"type": "INT64", "value": start}},
                        {"fieldName": "direction", "comparator": "EQUALS",
                         "fieldValue": {"type": "STRING", "value": "ASCENDING"}},
                    ],
                }})
            rows = page.get("records")
            if not isinstance(rows, list) or page.get("serverErrorCode"):
                raise ICloudPhotosError("CloudKit returned an invalid album page")
            new_assets, asset_rows = 0, 0
            for row in rows:
                if not isinstance(row, dict) or not isinstance(name := row.get("recordName"), str):
                    raise ICloudPhotosError("CloudKit returned an invalid album record")
                if row.get("recordType") == "CPLAsset":
                    asset_rows += 1
                    new_assets += name not in records
                records[name] = row
            if len(records) > 12000:
                raise ICloudPhotosError("CloudKit album exceeds the size limit")
            if changes:
                if not page.get("moreComing"):
                    return records
                cursor = page.get("syncToken")
                if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                    raise ICloudPhotosError("CloudKit returned an invalid album cursor")
                seen_cursors.add(cursor)
            else:
                if not asset_rows:
                    return records
                if not new_assets:
                    raise ICloudPhotosError("CloudKit album page repeated")
                start += asset_rows
        raise ICloudPhotosError("CloudKit album exceeds the page limit")

    @staticmethod
    def _field(record: dict, name: str) -> object:
        fields = record.get("fields")
        field = fields.get(name) if isinstance(fields, dict) else None
        return field.get("value") if isinstance(field, dict) else None

    @classmethod
    def _removed(cls, record: dict) -> bool:
        return bool(record.get("deleted") or any(cls._field(record, name)
                    for name in ("isHidden", "isDeleted", "isExpunged")))

    @classmethod
    def _photos(cls, records: dict) -> tuple[SourcePhoto, ...]:
        output = []
        for guid, record in records.items():
            if record.get("recordType") != "CPLAsset" or cls._removed(record):
                continue
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,220}", guid):
                raise ICloudPhotosError("CloudKit returned an invalid photo ID")
            ref = cls._field(record, "masterRef")
            master_name = ref.get("recordName") if isinstance(ref, dict) else None
            master = records.get(master_name) if isinstance(master_name, str) else None
            if not isinstance(master, dict) or master.get("recordType") != "CPLMaster":
                raise ICloudPhotosError("CloudKit photo metadata is incomplete")
            kind = cls._field(master, "itemType")
            if cls._removed(master) or (isinstance(kind, str) and kind in cls._video_types):
                continue
            url = None
            width = height = None
            for field in cls._image_fields:
                for candidate in (record, master):
                    rendition = cls._field(candidate, field)
                    if not isinstance(rendition, dict) or not isinstance(raw := rendition.get("downloadURL"), str):
                        continue
                    prefix = field.removesuffix("Res")
                    file_type = cls._field(candidate, prefix + "FileType")
                    if field == "resOriginalRes":
                        # An original can be HEIC / RAW or exceed our download limit.
                        # If it isn't a known readable type, use Apple's JPEG thumbnail.
                        size = cls._field(candidate, prefix + "FileSize")
                        if (not isinstance(file_type, str) or file_type.lower() not in cls._usable_original_types
                                or type(size) is int and not 0 < size <= cls._max_original_bytes):
                            continue
                    extension = file_type if isinstance(file_type, str) else "public.jpeg"
                    expanded = raw.replace("${f}", quote(extension, safe=""))
                    if is_icloud_image_url(expanded):
                        url = expanded
                        width = ICloudPublicAlbum._dimension(cls._field(candidate, prefix + "Width"))
                        height = ICloudPublicAlbum._dimension(cls._field(candidate, prefix + "Height"))
                        break
                if url:
                    break
            if not url:
                raise ICloudPhotosError("CloudKit did not return a readable photo")
            created = cls._field(record, "assetDate") or cls._field(master, "originalCreationDate")
            output.append(SourcePhoto("icloud:ck:" + guid, url, width, height,
                                      created_at=int(created) if type(created) in (float, int)
                                      and 0 <= created < 10**15 else None))
        if not output:
            raise ICloudPhotosError("The iCloud album contains no readable photos", reason="empty")
        return tuple(output)

    def _fetch_sync(self) -> AlbumSnapshot:
        host, token, zone = self._resolve()
        try:
            photos = self._photos(self._read_records(host, token, zone, changes=False))
        except ICloudPhotosError as exc:
            # A different listing endpoint can help with a format or index issue,
            # but not if access is denied or the upstream service cannot be reached.
            if exc.reason not in {"response", "empty"}:
                raise
            photos = self._photos(self._read_records(host, token, zone, changes=True))
        return AlbumSnapshot("icloud:ck:" + self.key, "iCloud Fotos", photos)

    async def fetch(self) -> AlbumSnapshot:
        return await asyncio.to_thread(self._fetch_sync)
