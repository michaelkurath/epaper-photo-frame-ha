"""Optional calibrated Spectra 6 conversion; only the six wire inks are emitted."""
from __future__ import annotations

from functools import lru_cache
from math import hypot
from pathlib import Path

from PIL import Image

HQ_RENDER_VERSION = "opendisplay-7.1.0-waveshare-v2-dbs2-v1"


@lru_cache(maxsize=1)
def palette():
    from epaper_dithering import Palette

    # The upstream measurements are a starting point, not a calibration of
    # the individual Forma panel. The entries are reordered to our wire order.
    p = Palette.load(str(Path(__file__).parent / "data" / "spectra6_hq_palette.json"))
    assert [p.index_of(name) for name in ("white", "black", "red", "yellow", "blue", "green")] == list(range(6))
    return p


def quantize_hq(image: Image.Image, strength: int) -> Image.Image:
    from epaper_dithering import DbsParams, DitherOptions, dither_image

    measured = palette()
    # At lower strength, move the source towards its calibrated nearest ink,
    # matching the existing strength control's interpolation semantics.
    if strength < 100:
        nearest = dither_image(image, measured, DitherOptions(mode="none"))
        image = Image.blend(nearest.convert("RGB"), image, strength / 100)
    large = max(image.size) > 800
    ppi = hypot(*image.size) / (13.3 if large else 7.3)
    # Limit DBS passes for a bounded local-server workload; no firmware change.
    result = dither_image(image, measured, DitherOptions(
        mode="burkes", tone=.3, gamut=.8,
        dbs=DbsParams(viewing_distance_cm=65 if large else 50, ppi=ppi, max_passes=2),
    ))
    if result.mode != "P" or result.size != image.size or result.getextrema()[1] > 5:
        raise ValueError("HQ converter returned invalid Spectra 6 indices")
    return result
