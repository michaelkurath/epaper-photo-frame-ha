from __future__ import annotations

import json
import random
import sqlite3
import time
from pathlib import Path
from typing import Literal
from uuid import uuid4

from frame_app.image_pipeline import MAX_CROP_SCALE, MIN_CROP_SCALE
from frame_app.models import AlbumSnapshot, StoredPhoto


QUEUED_PHOTO_KEY = "queued_photo"
QUEUE_TAIL_KEY = "photo_queue_tail"
AUTO_PHOTO_KEY = "automatic_photo"
DISPLAYED_PHOTO_KEY = "confirmed_display_photo"
FIRST_ALBUM_URL_KEY = "first_album_url"
SECOND_ALBUM_URL_KEY = "second_album_url"


# Provider timestamps can use milliseconds or microseconds; uploads use UNIX
# seconds. Compare the same time unit without rewriting saved catalogue data.
PHOTO_DATE = """CASE
    WHEN created_at >= 100000000000000 THEN created_at / 1000000.0
    WHEN created_at >= 100000000000 THEN created_at / 1000.0
    ELSE COALESCE(created_at, discovered_at)
END"""


class Catalogue:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS photos (
                    id TEXT PRIMARY KEY,
                    source_url TEXT NOT NULL,
                    width INTEGER,
                    height INTEGER,
                    created_at INTEGER,
                    discovered_at INTEGER NOT NULL,
                    last_seen_at INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    shown_count INTEGER NOT NULL DEFAULT 0,
                    last_shown_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS local_photos (id TEXT PRIMARY KEY, bytes INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS photo_favorites (photo_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS album_membership (
                    slot INTEGER NOT NULL CHECK (slot IN (1, 2)),
                    photo_id TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    PRIMARY KEY (slot, photo_id)
                );
                CREATE INDEX IF NOT EXISTS album_membership_photo
                    ON album_membership (photo_id, slot);
                CREATE TABLE IF NOT EXISTS devices (
                    id TEXT PRIMARY KEY,
                    firmware_version TEXT,
                    status TEXT NOT NULL,
                    frame_id TEXT,
                    battery_percent INTEGER,
                    wifi_rssi INTEGER,
                    cycle_ms INTEGER,
                    detail TEXT,
                    last_seen_at INTEGER NOT NULL,
                    last_displayed_at INTEGER,
                    last_error_at INTEGER,
                    last_error_detail TEXT,
                    estimated_wake_at INTEGER,
                    battery_mv INTEGER,
                    battery_read_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS photo_deliveries (
                    delivery_id TEXT PRIMARY KEY,
                    photo_id TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            # Existing active photos all belonged to the configured first album.
            db.execute("BEGIN IMMEDIATE")
            if self._state_in(db, "album_membership_migrated") is None:
                db.execute("""INSERT OR IGNORE INTO album_membership (slot, photo_id, source_url)
                              SELECT 1, id, source_url FROM photos WHERE active = 1""")
                self._set_state_in(db, "album_membership_migrated", "1")
            # Upgrade existing catalogues without dropping telemetry or
            # inferring a refresh from a historical sleeping report.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(devices)")}
            for name, kind in (
                ("last_displayed_at", "INTEGER"),
                ("last_error_at", "INTEGER"),
                ("last_error_detail", "TEXT"),
                ("estimated_wake_at", "INTEGER"),
                ("battery_mv", "INTEGER"),
                ("battery_read_at", "INTEGER"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE devices ADD COLUMN {name} {kind}")
            db.execute(
                """UPDATE devices SET last_displayed_at = last_seen_at
                   WHERE status = 'displayed' AND last_displayed_at IS NULL"""
            )
            db.execute(
                """UPDATE devices SET last_error_at = last_seen_at, last_error_detail = detail
                   WHERE status = 'error' AND last_error_at IS NULL"""
            )
            # Older versions kept only the latest report. Seed from an explicit
            # displayed report with a known photo, never from a browser preview.
            if self._state_in(db, DISPLAYED_PHOTO_KEY) is None:
                prior = db.execute(
                    """SELECT p.id FROM devices d JOIN photos p ON p.id = d.frame_id
                       WHERE d.status = 'displayed' AND d.id != 'browser-simulator'
                       ORDER BY d.last_seen_at DESC LIMIT 1"""
                ).fetchone()
                if prior:
                    self._set_state_in(db, DISPLAYED_PHOTO_KEY, prior["id"])

    def sync(self, snapshot: AlbumSnapshot, now: int | None = None) -> None:
        self.sync_albums({1: snapshot}, set(), now=now)

    def sync_albums(
        self,
        snapshots: dict[int, AlbumSnapshot],
        failed_slots: set[int],
        *,
        first_url: str | None = None,
        second_url: str | None = None,
        now: int | None = None,
    ) -> None:
        timestamp = int(time.time()) if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if first_url is not None:
                self._set_state_in(db, FIRST_ALBUM_URL_KEY, first_url)
            if second_url is not None:
                self._set_state_in(db, SECOND_ALBUM_URL_KEY, second_url)
            for slot, snapshot in snapshots.items():
                db.execute("DELETE FROM album_membership WHERE slot = ?", (slot,))
                for photo in snapshot.photos:
                    db.execute(
                        """
                        INSERT INTO photos (
                            id, source_url, width, height, created_at, discovered_at, last_seen_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            width = COALESCE(excluded.width, photos.width),
                            height = COALESCE(excluded.height, photos.height),
                            created_at = COALESCE(excluded.created_at, photos.created_at),
                            last_seen_at = excluded.last_seen_at
                        """,
                        (photo.id, photo.url, photo.width, photo.height, photo.created_at,
                         timestamp, timestamp),
                    )
                    db.execute("""INSERT OR REPLACE INTO album_membership (slot, photo_id, source_url)
                                  VALUES (?, ?, ?)""", (slot, photo.id, photo.url))
                prefix = "" if slot == 1 else "second_"
                self._set_state_in(db, prefix + "album_id", snapshot.id)
                self._set_state_in(db, prefix + "album_title", snapshot.title)
                self._set_state_in(db, prefix + "last_sync", str(timestamp))
                self._set_state_in(db, prefix + "last_error", "")
            for slot in failed_slots:
                prefix = "" if slot == 1 else "second_"
                self._set_state_in(db, prefix + "last_error",
                                   "Album nicht erreichbar oder nicht vollständig lesbar.")
            # Update the union once, after all valid snapshots have landed. A photo
            # can move between sources during one sync without losing its queue.
            if snapshots:
                self._reconcile_album_membership(db)

    @classmethod
    def _reconcile_album_membership(cls, db: sqlite3.Connection) -> None:
        db.execute("""UPDATE photos SET active = (EXISTS (
                          SELECT 1 FROM album_membership AS m WHERE m.photo_id = photos.id
                      ) OR EXISTS (SELECT 1 FROM local_photos WHERE id = photos.id))""")
        db.execute("""UPDATE photos SET source_url = (
                          SELECT m.source_url FROM album_membership AS m
                          WHERE m.photo_id = photos.id ORDER BY m.slot LIMIT 1
                      ) WHERE active = 1 AND NOT EXISTS (SELECT 1 FROM local_photos WHERE id = photos.id)""")
        cls._set_queue_in(db, cls._queue_in(db))
        if cls._pending_in(db, AUTO_PHOTO_KEY) is None:
            db.execute("DELETE FROM state WHERE key = ?", (AUTO_PHOTO_KEY,))

    def local_status(self) -> list[dict]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT p.id, p.width, p.height, p.created_at, l.bytes
                FROM local_photos l JOIN photos p ON l.id = p.id
                ORDER BY p.created_at DESC, p.id
            """)]

    def add_local_photo(self, photo_id: str, width: int, height: int, size: int) -> None:
        now = int(time.time())
        with self._connect() as db:
            db.execute("""
                INSERT INTO photos (id, source_url, width, height, created_at, discovered_at, last_seen_at)
                VALUES (?, '', ?, ?, ?, ?, ?)
            """, (photo_id, width, height, now, now, now))
            db.execute("INSERT INTO local_photos VALUES (?, ?)", (photo_id, size))

    def remove_local_photo(self, photo_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("DELETE FROM local_photos WHERE id = ?", (photo_id,)).rowcount:
                return False
            db.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
            db.execute("DELETE FROM photo_favorites WHERE photo_id = ?", (photo_id,))
            db.execute("DELETE FROM photo_deliveries WHERE photo_id = ?", (photo_id,))
            db.execute("DELETE FROM state WHERE value = ? AND key IN (?, ?, ?, ?)",
                       (photo_id, DISPLAYED_PHOTO_KEY, "current_photo_id", "preview_photo_id",
                        "simulator_photo_id"))
            db.execute("DELETE FROM state WHERE key IN (?, ?)",
                       (f"focus:{photo_id}", f"framing:{photo_id}"))
            self._reconcile_album_membership(db)
            return True

    def remove_album(self, slot: Literal[1, 2]) -> None:
        prefix = "" if slot == 1 else "second_"
        keys = tuple(prefix + name for name in ("album_id", "album_title", "last_sync", "last_error"))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM album_membership WHERE slot = ?", (slot,))
            db.execute("DELETE FROM state WHERE key IN (?, ?, ?, ?)", keys)
            if slot == 1:
                # An empty override explicitly suppresses the legacy add-on
                # link; a missing override would load it again at startup.
                self._set_state_in(db, FIRST_ALBUM_URL_KEY, "")
            else:
                db.execute("DELETE FROM state WHERE key = ?", (SECOND_ALBUM_URL_KEY,))
            self._reconcile_album_membership(db)

    def photo_urls(self, photo_id: str) -> tuple[str, ...]:
        with self._connect() as db:
            urls = db.execute("""
                SELECT source_url FROM album_membership WHERE photo_id = ? ORDER BY slot
            """, (photo_id,)).fetchall()
        return tuple(dict.fromkeys(row["source_url"] for row in urls))

    @staticmethod
    def _set_state_in(db: sqlite3.Connection, key: str, value: str) -> None:
        db.execute(
            """
            INSERT INTO state(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as db:
            self._set_state_in(db, key, value)

    def get_state(self, key: str) -> str | None:
        with self._connect() as db:
            return self._state_in(db, key)

    @staticmethod
    def _state_in(db: sqlite3.Connection, key: str) -> str | None:
        row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    @classmethod
    def _pending_in(cls, db: sqlite3.Connection, key: str) -> dict[str, str] | None:
        value = cls._state_in(db, key)
        if not value:
            return None
        try:
            pending = json.loads(value)
            if not isinstance(pending["photo_id"], str) or not isinstance(pending["delivery_id"], str):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        active = db.execute(
            "SELECT 1 FROM photos WHERE id = ? AND active = 1", (pending["photo_id"],)
        ).fetchone()
        return pending if active else None


    @classmethod
    def _queue_in(cls, db: sqlite3.Connection) -> list[str]:
        head = cls._pending_in(db, QUEUED_PHOTO_KEY)
        tail = json.loads(cls._state_in(db, QUEUE_TAIL_KEY) or "[]")
        active = {row["id"] for row in db.execute("SELECT id FROM photos WHERE active = 1")}
        return ([head["photo_id"]] if head else []) + [item for item in tail if item in active]

    @classmethod
    def _set_queue_in(cls, db: sqlite3.Connection, photo_ids: list[str]) -> None:
        head = cls._pending_in(db, QUEUED_PHOTO_KEY)
        if photo_ids:
            if head is None or head["photo_id"] != photo_ids[0]:
                cls._set_state_in(db, QUEUED_PHOTO_KEY, json.dumps(
                    {"photo_id": photo_ids[0], "delivery_id": f"queue-{uuid4().hex}"}
                ))
        else:
            db.execute("DELETE FROM state WHERE key = ?", (QUEUED_PHOTO_KEY,))
        cls._set_state_in(db, QUEUE_TAIL_KEY, json.dumps(photo_ids[1:]))

    def queue_photo(self, photo_id: str) -> dict[str, str]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM photos WHERE id = ? AND active = 1", (photo_id,)).fetchone():
                raise LookupError("Photo is no longer in the album")
            ids = self._queue_in(db)
            if photo_id not in ids and len(ids) >= 500:
                raise ValueError("Die Warteschlange ist voll.")
            self._set_queue_in(db, [photo_id] + [item for item in ids if item != photo_id])
            pending = self._pending_in(db, QUEUED_PHOTO_KEY)
            assert pending is not None
            return pending

    def queued_photo(self) -> dict[str, str] | None:
        with self._connect() as db:
            return self._pending_in(db, QUEUED_PHOTO_KEY)

    def queue_order(self) -> list[str]:
        with self._connect() as db:
            db.execute("BEGIN")
            return self._queue_in(db)

    def set_queue_order(self, photo_ids: list[str], *, expected: list[str] | None = None) -> bool:
        if len(photo_ids) > 500 or len(photo_ids) != len(set(photo_ids)):
            raise ValueError("Die Warteschlange darf bis zu 500 unterschiedliche Fotos enthalten.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if expected is not None and expected != self._queue_in(db):
                return False
            active = {row["id"] for row in db.execute("SELECT id FROM photos WHERE active = 1")}
            if not set(photo_ids).issubset(active):
                raise LookupError("Ein Foto ist nicht mehr im Album.")
            self._set_queue_in(db, photo_ids)
            return True

    def cancel_queued_photo(self) -> None:
        self.set_queue_order([])

    def photo_page(self, offset: int, limit: int, favorites_only: bool) -> dict[str, object]:
        with self._connect() as db:
            db.execute("BEGIN")
            where = """
                FROM photos AS p LEFT JOIN photo_favorites AS f ON f.photo_id = p.id
                WHERE p.active = 1 AND (? = 0 OR f.photo_id IS NOT NULL)
            """
            total = db.execute("SELECT count(*) " + where, (favorites_only,)).fetchone()[0]
            rows = db.execute(
                "SELECT p.id, f.photo_id IS NOT NULL AS favorite " + where
                + " ORDER BY p.discovered_at DESC, p.id LIMIT ? OFFSET ?",
                (favorites_only, limit, offset),
            ).fetchall()
            return {"items": [{"photo_id": row["id"], "favorite": bool(row["favorite"])} for row in rows],
                    "total": total, "offset": offset, "limit": limit}

    def set_favorite(self, photo_id: str, favorite: bool) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM photos WHERE id = ? AND active = 1", (photo_id,)).fetchone():
                raise LookupError("Das Foto ist nicht mehr im Album.")
            if favorite:
                db.execute("INSERT OR IGNORE INTO photo_favorites VALUES (?)", (photo_id,))
            else:
                db.execute("DELETE FROM photo_favorites WHERE photo_id = ?", (photo_id,))

    def slideshow(self) -> dict[str, str | None]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            displayed = self._state_in(db, DISPLAYED_PHOTO_KEY)
            baseline = displayed or self._state_in(db, "current_photo_id")
            pending = self._pending_in(db, QUEUED_PHOTO_KEY)
            if pending is not None:
                return {"current_photo_id": displayed, "next_photo_id": pending["photo_id"],
                        "next_mode": "manual", "delivery_id": pending["delivery_id"]}
            pending = self._pending_in(db, AUTO_PHOTO_KEY)
            if pending is not None and pending["photo_id"] == baseline:
                alternative = db.execute(
                    "SELECT 1 FROM photos WHERE active = 1 AND id != ? LIMIT 1", (baseline,)
                ).fetchone()
                if alternative:
                    pending = None
            if pending is None:
                photo = self._choose_next_in(db, baseline)
                if photo is not None:
                    pending = {"photo_id": photo.id, "delivery_id": f"auto-{uuid4().hex}"}
                    self._set_state_in(db, AUTO_PHOTO_KEY, json.dumps(pending))
            return {"current_photo_id": displayed, "next_mode": "automatic",
                    "next_photo_id": pending["photo_id"] if pending else None,
                    "delivery_id": pending["delivery_id"] if pending else None}

    def issue_photo(self, photo_id: str, delivery_id: str, mode: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            chosen = self._pending_in(db, QUEUED_PHOTO_KEY)
            if mode == "automatic" and chosen is None:
                chosen = self._pending_in(db, AUTO_PHOTO_KEY)
            if chosen != {"photo_id": photo_id, "delivery_id": delivery_id}:
                return False
            db.execute("INSERT OR IGNORE INTO photo_deliveries (delivery_id, photo_id) VALUES (?, ?)",
                       (delivery_id, photo_id))
            db.execute("""DELETE FROM photo_deliveries WHERE rowid IN (
                            SELECT rowid FROM photo_deliveries ORDER BY rowid DESC LIMIT -1 OFFSET 64
                          )""")
            return True

    @classmethod
    def _confirm_photo_in(cls, db: sqlite3.Connection, frame_id: str, timestamp: int) -> str:
        prior = cls._state_in(db, DISPLAYED_PHOTO_KEY)
        issued = db.execute("SELECT * FROM photo_deliveries WHERE delivery_id = ?", (frame_id,)).fetchone()
        photo_id = issued["photo_id"] if issued else frame_id
        if issued and issued["acknowledged"]:
            return photo_id

        for key in (QUEUED_PHOTO_KEY, AUTO_PHOTO_KEY):
            pending = cls._pending_in(db, key)
            if pending and pending["delivery_id"] == frame_id:
                # Also support a matching manual download already in flight at upgrade.
                photo_id = pending["photo_id"]
                if key == QUEUED_PHOTO_KEY:
                    cls._set_queue_in(db, cls._queue_in(db)[1:])
                else:
                    db.execute("DELETE FROM state WHERE key = ?", (key,))
        if not db.execute("SELECT 1 FROM photos WHERE id = ?", (photo_id,)).fetchone():
            return frame_id
        if issued:
            db.execute("UPDATE photo_deliveries SET acknowledged = 1 WHERE delivery_id = ?", (frame_id,))
        if prior != photo_id or issued:
            db.execute("UPDATE photos SET shown_count = shown_count + 1, last_shown_at = ? WHERE id = ?",
                       (timestamp, photo_id))
        cls._set_state_in(db, DISPLAYED_PHOTO_KEY, photo_id)
        cls._set_state_in(db, "current_photo_id", photo_id)
        cls._set_state_in(db, "last_frame_at", str(timestamp))
        return photo_id

    def set_focus(self, photo_id: str, x: float, y: float, crop_scale: float | None = None) -> None:
        value = f"{x:.6f},{y:.6f}"
        if crop_scale is not None:
            value += f",{crop_scale:.6f}"
        self.set_state(f"focus:{photo_id}", value)

    def clear_focus(self, photo_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM state WHERE key = ?", (f"focus:{photo_id}",))

    def get_framing(self, photo_id: str) -> tuple[float, float, float | None] | None:
        value = self.get_state(f"focus:{photo_id}")
        if not value:
            return None
        try:
            parts = [float(part) for part in value.split(",")]
        except (TypeError, ValueError):
            return None
        if len(parts) not in (2, 3):
            return None
        x, y = parts[:2]
        scale = parts[2] if len(parts) == 3 else None
        if not 0.0 <= x <= 1.0 or not 0.0 <= y <= 1.0:
            return None
        if scale is not None and not MIN_CROP_SCALE <= scale <= MAX_CROP_SCALE:
            return None
        return x, y, scale

    def get_focus(self, photo_id: str) -> tuple[float, float] | None:
        framing = self.get_framing(photo_id)
        return framing[:2] if framing else None

    def record_device_report(
        self,
        *,
        device_id: str,
        firmware_version: str | None,
        status: str,
        frame_id: str | None,
        battery_percent: int | None,
        wifi_rssi: int | None,
        cycle_ms: int | None,
        detail: str | None,
        wake_interval_seconds: int | None = None,
        now: int | None = None,
        battery_mv: int | None = None,
    ) -> dict[str, object]:
        timestamp = int(time.time()) if now is None else now
        displayed = timestamp if status == "displayed" else None
        failed = timestamp if status == "error" else None
        estimated_wake = (
            timestamp + wake_interval_seconds
            if status == "sleeping" and detail == "timer"
            and wake_interval_seconds is not None and wake_interval_seconds > 0
            else None
        )
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (
                device_id != "browser-simulator" and status == "displayed"
                and frame_id is not None
            ):
                # Persist the successful display and clear the matching queue
                # item together, not on download or a simulator report.
                frame_id = self._confirm_photo_in(db, frame_id, timestamp)
            db.execute(
                """
                INSERT INTO devices (
                    id, firmware_version, status, frame_id, battery_percent,
                    wifi_rssi, cycle_ms, detail, last_seen_at,
                    last_displayed_at, last_error_at, last_error_detail, estimated_wake_at,
                    battery_mv, battery_read_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    firmware_version = excluded.firmware_version,
                    status = excluded.status,
                    frame_id = excluded.frame_id,
                    battery_percent = excluded.battery_percent,
                    wifi_rssi = excluded.wifi_rssi,
                    cycle_ms = excluded.cycle_ms,
                    detail = excluded.detail,
                    last_seen_at = excluded.last_seen_at,
                    last_displayed_at = COALESCE(excluded.last_displayed_at, devices.last_displayed_at),
                    last_error_at = CASE excluded.status
                        WHEN 'displayed' THEN NULL
                        WHEN 'error' THEN excluded.last_error_at
                        ELSE devices.last_error_at END,
                    last_error_detail = CASE excluded.status
                        WHEN 'displayed' THEN NULL
                        WHEN 'error' THEN excluded.last_error_detail
                        ELSE devices.last_error_detail END,
                    estimated_wake_at = excluded.estimated_wake_at,
                    battery_mv = COALESCE(excluded.battery_mv, devices.battery_mv),
                    battery_read_at = COALESCE(excluded.battery_read_at, devices.battery_read_at)
                """,
                (
                    device_id,
                    firmware_version,
                    status,
                    frame_id,
                    battery_percent,
                    wifi_rssi,
                    cycle_ms,
                    detail,
                    timestamp,
                    displayed,
                    failed,
                    detail if failed is not None else None,
                    estimated_wake,
                    battery_mv,
                    timestamp if battery_mv is not None else None,
                ),
            )
        return {"accepted": True, "server_time": timestamp}

    def devices(self) -> list[dict[str, object]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM devices ORDER BY last_seen_at DESC"
            ).fetchall()
        return [
            {
                "device_id": row["id"],
                "firmware_version": row["firmware_version"],
                "status": row["status"],
                "frame_id": row["frame_id"],
                "battery_percent": row["battery_percent"],
                "battery_mv": row["battery_mv"],
                "battery_read_at": row["battery_read_at"],
                "wifi_rssi": row["wifi_rssi"],
                "cycle_ms": row["cycle_ms"],
                "detail": row["detail"],
                "last_seen_at": row["last_seen_at"],
                "last_displayed_at": row["last_displayed_at"],
                "last_error_at": row["last_error_at"],
                "last_error_detail": row["last_error_detail"],
                "estimated_wake_at": row["estimated_wake_at"],
            }
            for row in rows
        ]

    @staticmethod
    def _stored(row: sqlite3.Row) -> StoredPhoto:
        return StoredPhoto(
            id=row["id"],
            source_url=row["source_url"],
            width=row["width"],
            height=row["height"],
            created_at=row["created_at"],
            shown_count=row["shown_count"],
            last_shown_at=row["last_shown_at"],
        )

    def get_photo(self, photo_id: str, *, active_only: bool = False) -> StoredPhoto | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM photos WHERE id = ? AND (active = 1 OR ? = 0)",
                (photo_id, active_only),
            ).fetchone()
        return self._stored(row) if row else None

    def preview_photo(self) -> StoredPhoto | None:
        with self._connect() as db:
            row = db.execute(
                f"""
                SELECT * FROM photos WHERE active = 1
                ORDER BY shown_count ASC, {PHOTO_DATE} DESC
                LIMIT 1
                """
            ).fetchone()
        return self._stored(row) if row else None

    def choose_next(self) -> StoredPhoto | None:
        current_id = self.get_state("current_photo_id")
        with self._connect() as db:
            return self._choose_next_in(db, current_id)

    @classmethod
    def _choose_next_in(cls, db: sqlite3.Connection, current_id: str | None) -> StoredPhoto | None:
        unseen = db.execute(
                f"""
                SELECT * FROM photos
                WHERE active = 1 AND shown_count = 0 AND id != COALESCE(?, '')
                ORDER BY {PHOTO_DATE} DESC, id
                LIMIT 1
                """,
                (current_id,),
        ).fetchone()
        if unseen:
            return cls._stored(unseen)
        rows = db.execute(
                """
                SELECT * FROM photos
                WHERE active = 1 AND id != COALESCE(?, '')
                """,
                (current_id,),
        ).fetchall()
        if not rows and current_id:
            row = db.execute("SELECT * FROM photos WHERE active = 1 AND id = ?", (current_id,)).fetchone()
            return cls._stored(row) if row else None
        return cls._stored(random.SystemRandom().choice(rows)) if rows else None

    def browse_photo(self, cursor: str | None, mode: str) -> StoredPhoto | None:
        with self._connect() as db:
            rows = db.execute(f"""SELECT * FROM photos WHERE active = 1
                                 ORDER BY {PHOTO_DATE} DESC, id""").fetchall()
        if not rows:
            return None
        index = next((i for i, row in enumerate(rows) if row["id"] == cursor), None)
        if mode == "random" and len(rows) > 1:
            return self._stored(random.SystemRandom().choice([row for row in rows if row["id"] != cursor]))
        step = -1 if mode == "previous" else 1
        return self._stored(rows[(index + step) % len(rows)] if index is not None else rows[0])

    def choose_random(self) -> StoredPhoto | None:
        current_id = self.get_state("current_photo_id")
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT * FROM photos
                WHERE active = 1 AND id != COALESCE(?, '')
                """,
                (current_id,),
            ).fetchall()
            if not rows and current_id:
                row = db.execute(
                    "SELECT * FROM photos WHERE active = 1 AND id = ?", (current_id,)
                ).fetchone()
                return self._stored(row) if row else None
        return self._stored(random.SystemRandom().choice(rows)) if rows else None

    def choose_previous(self) -> StoredPhoto | None:
        current_id = self.get_state("current_photo_id")
        with self._connect() as db:
            row = db.execute(
                """
                SELECT * FROM photos
                WHERE active = 1
                  AND id != COALESCE(?, '')
                  AND last_shown_at IS NOT NULL
                ORDER BY last_shown_at DESC
                LIMIT 1
                """,
                (current_id,),
            ).fetchone()
        return self._stored(row) if row else None

    def mark_shown(self, photo_id: str, now: int | None = None) -> None:
        timestamp = now or int(time.time())
        with self._connect() as db:
            db.execute(
                """
                UPDATE photos
                SET shown_count = shown_count + 1, last_shown_at = ?
                WHERE id = ?
                """,
                (timestamp, photo_id),
            )
            self._set_state_in(db, "current_photo_id", photo_id)
            self._set_state_in(db, "last_frame_at", str(timestamp))

    def status(self, *, first_configured_in_app: bool = True) -> dict[str, object]:
        with self._connect() as db:
            counts = db.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN shown_count = 0 THEN 1 ELSE 0 END) AS new_count
                FROM photos WHERE active = 1
                """
            ).fetchone()
            state_rows = db.execute("SELECT key, value FROM state").fetchall()
            per_album = {row["slot"]: row["count"] for row in db.execute(
                "SELECT slot, COUNT(*) AS count FROM album_membership GROUP BY slot"
            )}
        state = {row["key"]: row["value"] for row in state_rows}
        albums = []
        for slot, prefix in ((1, ""), (2, "second_")):
            last_sync = state.get(prefix + "last_sync")
            saved_in_dashboard = bool(state.get(FIRST_ALBUM_URL_KEY if slot == 1 else SECOND_ALBUM_URL_KEY))
            configured = saved_in_dashboard or (
                slot == 1 and first_configured_in_app and FIRST_ALBUM_URL_KEY not in state
            )
            albums.append({
                "slot": slot,
                "configured": configured,
                "from_app_configuration": configured and not saved_in_dashboard,
                "title": state.get(prefix + "album_title"),
                "photo_count": per_album.get(slot, 0),
                "last_sync": int(last_sync) if last_sync else None,
                "error": state.get(prefix + "last_error") or None,
            })
        return {
            "albums": albums,
            "album_title": state.get("album_title"),
            "photo_count": int(counts["total"] or 0),
            "new_photo_count": int(counts["new_count"] or 0),
            "last_sync": int(state["last_sync"]) if state.get("last_sync") else None,
            "last_frame_at": (
                int(state["last_frame_at"]) if state.get("last_frame_at") else None
            ),
            "last_error": state.get("last_error") or None,
            "has_current_frame": bool(state.get("current_photo_id")),
            "devices": self.devices(),
        }
