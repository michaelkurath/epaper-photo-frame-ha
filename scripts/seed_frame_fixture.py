"""Seed a disposable app data directory; no Google account or network needed."""

from pathlib import Path
import sys

from PIL import Image

from frame_app.models import AlbumSnapshot, SourcePhoto
from frame_app.service import FrameService
from frame_app.storage import Catalogue


data_dir, prefix, first_colour, next_colour = sys.argv[1:]
data = Path(data_dir)
catalogue = Catalogue(data / "catalogue.sqlite3")
directory = data / "cache" / "original"
directory.mkdir(parents=True, exist_ok=True)

fixture = []
for i, colour in enumerate((first_colour, next_colour)):
    photo_id = f"{prefix}-{i}"
    photo_file = directory / (FrameService._cache_key(photo_id) + ".image")
    Image.new("RGB", (100, 100), colour).save(photo_file, format="PNG")
    fixture.append(SourcePhoto(photo_id, f"https://lh3.googleusercontent.com/{photo_id}", 100, 100))

catalogue.sync(AlbumSnapshot(prefix, prefix, tuple(fixture)))
catalogue.queue_photo(fixture[0].id)
