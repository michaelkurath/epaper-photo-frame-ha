from __future__ import annotations

import json
from colorsys import rgb_to_hsv
from io import BytesIO
from math import ceil, cos, floor, radians, sin
from pathlib import Path
from typing import Callable

from PIL import Image, ImageEnhance, ImageFilter, ImageOps, PngImagePlugin

from frame_app.hq_dither import quantize_hq


FaceBox = tuple[float, float, float, float]
FaceDetector = Callable[[Image.Image], list[FaceBox]]


SPECTRA6_PALETTE: tuple[tuple[int, int, int], ...] = (
    (255, 255, 255),
    (0, 0, 0),
    (220, 30, 30),
    (250, 210, 20),
    (25, 80, 190),
    (35, 145, 70),
)

# Smart Crop may leave slim borders instead of discarding more of the photo.
# Cropping starts only when a contained image would use less than this share of
# the target display, and then removes only enough material to reach it.
SMART_DEFAULT_UNUSED_PERCENT = 15
DITHER_DEFAULT_STRENGTH = 50
RENDER_CACHE_VERSION = "quality-v3-solid-photo-borders"
SMART_BORDER_MODES = {"white", "auto"}
PREVIEW_MAPPING_KEY = "frame_preview_mapping"
MIN_CROP_SCALE = 0.20
MAX_CROP_SCALE = 100.0


def _pixel_values(image: Image.Image):
    """Return flattened pixels across the supported Pillow versions."""
    flattened = getattr(image, "get_flattened_data", None)
    return flattened() if flattened is not None else image.getdata()


class ImagePipeline:
    def __init__(
        self,
        dimensions: tuple[int, int],
        *,
        fit_mode: str = "cover",
        dither: bool = True,
        dither_strength: int = DITHER_DEFAULT_STRENGTH,
        smart_unused_percent: int = SMART_DEFAULT_UNUSED_PERCENT,
        smart_border: str = "white",
        focus_point: tuple[float, float] | None = None,
        face_detector: FaceDetector | None = None,
        crop_scale: float | None = None,
        smart_focus_engine: str = "legacy",
        dither_engine: str = "legacy",
    ) -> None:
        self.dimensions = dimensions
        self.fit_mode = fit_mode
        self.dither = dither
        self.dither_strength = dither_strength
        self.dither_engine = dither_engine
        if dither_engine not in {"legacy", "hq"}:
            raise ValueError("dither_engine must be legacy or hq")
        self.smart_unused_percent = smart_unused_percent
        self.smart_border = smart_border
        self.smart_target_coverage = 1.0 - smart_unused_percent / 100
        self.focus_point = focus_point
        self.crop_scale = crop_scale
        self.face_detector = face_detector or self._detect_faces_opencv
        self.smart_focus_engine = smart_focus_engine
        self._use_onnx = smart_focus_engine == "onnx" and fit_mode == "smart" and face_detector is None
        if smart_focus_engine not in {"legacy", "onnx"}:
            raise ValueError("smart_focus_engine must be legacy or onnx")
        if fit_mode not in {"cover", "contain", "smart"}:
            raise ValueError("fit_mode must be cover, contain or smart")
        if not 0 <= smart_unused_percent <= 40:
            raise ValueError("smart_unused_percent must be between 0 and 40")
        if smart_border not in SMART_BORDER_MODES:
            raise ValueError("smart_border must be white or auto")
        if not 0 <= dither_strength <= 100:
            raise ValueError("dither_strength must be between 0 and 100")
        if focus_point and not all(0.0 <= value <= 1.0 for value in focus_point):
            raise ValueError("focus_point coordinates must be between 0 and 1")
        if crop_scale is not None and (focus_point is None or not MIN_CROP_SCALE <= crop_scale <= MAX_CROP_SCALE):
            raise ValueError("crop_scale needs a focus point and must be between 0.20 and 100")

    @staticmethod
    def _palette_image() -> Image.Image:
        palette = Image.new("P", (1, 1))
        flat = [channel for colour in SPECTRA6_PALETTE for channel in colour]
        palette.putpalette(flat + [0] * (768 - len(flat)))
        return palette

    @staticmethod
    def _detect_faces_opencv(image: Image.Image) -> list[FaceBox]:
        try:
            import cv2
            import numpy as np
        except (ImportError, RuntimeError):
            return []

        bundled = Path(__file__).parent / "data" / "haarcascade_frontalface_default.xml"
        cv2_data = getattr(cv2, "data", None)
        candidates = [bundled]
        if cv2_data is not None:
            haarcascades = getattr(cv2_data, "haarcascades", "")
            if haarcascades:
                candidates.append(Path(haarcascades) / bundled.name)
        cascade_path = next((path for path in candidates if path.is_file()), None)
        if cascade_path is None:
            return []

        try:
            classifier = cv2.CascadeClassifier(str(cascade_path))
            if classifier.empty():
                return []
            scale = min(1.0, 900 / max(image.size))
            sample = image.resize(
                (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                Image.Resampling.LANCZOS,
            )
            gray = ImageOps.grayscale(sample)
            for angle in (0, -22, 22):
                rotated = gray if angle == 0 else gray.rotate(
                    angle, Image.Resampling.BILINEAR, expand=True
                )
                detected = classifier.detectMultiScale(
                    np.asarray(rotated), scaleFactor=1.1, minNeighbors=5, minSize=(28, 28)
                )
                if len(detected):
                    return [
                        ImagePipeline._unrotate_box(box, sample.size, rotated.size, angle)
                        for box in detected
                    ]
            return []
        except Exception:
            # Face detection is an enhancement. Smart Crop must still fall back
            # to detail analysis if a platform OpenCV build cannot run it.
            return []

    @staticmethod
    def _unrotate_box(
        box, original: tuple[int, int], rotated: tuple[int, int], angle: int,
    ) -> FaceBox:
        """Return the detected rectangle in EXIF-oriented source coordinates."""
        x, y, w, h = box
        a = radians(angle)
        c, s = cos(a), sin(a)
        width, height = original
        cx, cy = rotated[0] / 2, rotated[1] / 2
        points = []
        for u, v in ((x, y), (x + w, y), (x, y + h), (x + w, y + h)):
            u, v = u - cx, v - cy
            points.append(((c * u - s * v + width / 2) / width,
                           (s * u + c * v + height / 2) / height))
        return (
            max(0.0, min(x for x, _ in points)), max(0.0, min(y for _, y in points)),
            min(1.0, max(x for x, _ in points)), min(1.0, max(y for _, y in points)),
        )

    @staticmethod
    def _detail_focus(image: Image.Image) -> tuple[float, float]:
        sample = ImageOps.grayscale(image).resize((64, 64), Image.Resampling.LANCZOS)
        # FIND_EDGES leaves the outer pixels unchanged. Ignore that artificial
        # border so bright edges of the original don't pull the crop off target.
        edges = sample.filter(ImageFilter.FIND_EDGES).crop((1, 1, 63, 63))
        values = list(_pixel_values(edges))
        total = sum(values)
        if total <= 0:
            return (0.5, 0.5)
        x = sum((index % 62 + 1.5) * value for index, value in enumerate(values)) / total
        y = sum((index // 62 + 1.5) * value for index, value in enumerate(values)) / total
        return (x / 64, y / 64)

    @staticmethod
    def _face_region(image: Image.Image, faces: list[FaceBox], padded: bool) -> tuple[int, int, int, int]:
        bounds = []
        for x0, y0, x1, y1 in faces:
            w, h = x1 - x0, y1 - y0
            if padded:
                x0, y0, x1, y1 = x0 - .20 * w, y0 - .38 * h, x1 + .20 * w, y1 + .22 * h
            bounds.append((max(0, floor(x0 * image.width)), max(0, floor(y0 * image.height)),
                           min(image.width, ceil(x1 * image.width)), min(image.height, ceil(y1 * image.height))))
        return (min(b[0] for b in bounds), min(b[1] for b in bounds),
                max(b[2] for b in bounds), max(b[3] for b in bounds))

    @staticmethod
    def _crop_origin(size: int, length: int, point: float, before: int, after: int) -> int:
        low = max(0, after - length)
        high = min(size - length, before)
        return min(max(round(point - length / 2), low), high)

    def _crop_box(self, image: Image.Image) -> tuple[int, int, int, int]:
        width, height = image.size
        if self.fit_mode == "contain":
            return (0, 0, width, height)
        w, h = self.dimensions
        if self.crop_scale is not None and self.focus_point is not None:
            scale = min(width / w, height / h) * self.crop_scale
            crop_w = max(1, round(w * scale))
            crop_h = max(1, round(h * scale))
            fx, fy = self.focus_point
            x = min(width - 1, max(1 - crop_w, round(fx * width - crop_w / 2)))
            y = min(height - 1, max(1 - crop_h, round(fy * height - crop_h / 2)))
            return (x, y, x + crop_w, y + crop_h)
        coverage = self.smart_target_coverage if self.fit_mode == "smart" else 1.0
        target_ratio = w / h
        if width / height > target_ratio:
            crop_w, crop_h = min(width, max(1, round(height * target_ratio / coverage))), height
        else:
            crop_w, crop_h = width, min(height, max(1, round(width / (target_ratio * coverage))))
        if (crop_w, crop_h) == image.size:
            return (0, 0, width, height)
        if self.focus_point is not None:
            fx, fy = self.focus_point
            x = self._crop_origin(width, crop_w, fx * width, width, 0)
            y = self._crop_origin(height, crop_h, fy * height, height, 0)
            return (x, y, x + crop_w, y + crop_h)

        detected = None
        subject = None
        if self._use_onnx:
            from . import subject_focus
            detected = subject_focus.detect_faces(image)
            if not detected:
                subject = subject_focus.detect_subject(image)
        if detected is None or (not detected and subject is None and self._use_onnx):
            detected = self.face_detector(image)
        faces = [
            face for face in detected
            if 0 <= face[0] < face[2] <= 1 and 0 <= face[1] < face[3] <= 1
        ]
        if faces:
            region = self._face_region(image, faces, padded=True)
            if self.fit_mode == "smart":
                # Zoom out only as far as needed, rather than cutting faces or
                # immediately falling back to the entire original.
                crop_w = max(crop_w, region[2] - region[0])
                crop_h = max(crop_h, region[3] - region[1])
            elif not self._region_fits(region, crop_w, crop_h):
                # Fill remains borderless. Try all faces without padding first,
                # then centre on the largest rather than a gap between faces.
                region = self._face_region(image, faces, padded=False)
                if not self._region_fits(region, crop_w, crop_h):
                    largest = max(faces, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                    region = self._face_region(image, [largest], padded=False)
            x0, y0, x1, y1 = region
            face_x, face_y = (x0 + x1) / 2, (y0 + y1) / 2
            if self._region_fits(region, crop_w, crop_h):
                x = self._crop_origin(width, crop_w, face_x, x0, x1)
                y = self._crop_origin(height, crop_h, face_y, y0, y1)
                return (x, y, x + crop_w, y + crop_h)
            fx, fy = face_x / width, (y0 + .4 * (y1 - y0)) / height
        elif subject and self.fit_mode == "smart" and 0 <= subject[0] < subject[2] <= 1 and 0 <= subject[1] < subject[3] <= 1:
            # Preserve the whole salient region; borders are preferable to
            # truncating a pet, object, or illustration.
            x0, y0, x1, y1 = self._face_region(image, [subject], padded=False)
            crop_w = max(crop_w, x1 - x0)
            crop_h = max(crop_h, y1 - y0)
            x = self._crop_origin(width, crop_w, (x0+x1)/2, x0, x1)
            y = self._crop_origin(height, crop_h, (y0+y1)/2, y0, y1)
            return (x, y, x+crop_w, y+crop_h)
        elif self.fit_mode == "smart":
            # If Smart has no reliable face and a tight crop would discard
            # almost half the photo, preserve the original. This matters for
            # tilted heads, drawings and subjects the detector cannot see.
            if coverage < 1.0 and min(crop_w / width, crop_h / height) < .55:
                return (0, 0, width, height)
            fx, fy = self._detail_focus(image)
        else:
            fx, fy = .5, .42 if height > width and crop_h < .72 * height else .5
        x = self._crop_origin(width, crop_w, fx * width, width, 0)
        y = self._crop_origin(height, crop_h, fy * height, height, 0)
        return (x, y, x + crop_w, y + crop_h)

    @staticmethod
    def _region_fits(region: tuple[int, int, int, int], width: int, height: int) -> bool:
        return region[2] - region[0] <= width and region[3] - region[1] <= height

    @staticmethod
    def _enhance(image: Image.Image) -> Image.Image:
        enhanced = ImageOps.autocontrast(image, cutoff=1)
        enhanced = ImageEnhance.Contrast(enhanced).enhance(1.06)
        return ImageEnhance.Color(enhanced).enhance(1.04)

    def _fit_with_mapping(self, image: Image.Image) -> tuple[Image.Image, list[float]]:
        image = ImageOps.exif_transpose(image).convert("RGB")
        crop = self._crop_box(image)
        if crop[0] < 0 or crop[1] < 0 or crop[2] > image.width or crop[3] > image.height:
            # Resize/enhance the real pixels separately: white padding is not
            # part of the photo and must not influence its colour or contrast.
            left, top, right, bottom = crop
            source = (max(0, left), max(0, top), min(right, image.width), min(bottom, image.height))
            w, h = self.dimensions
            sx, sy = w / (right - left), h / (bottom - top)
            x0 = min(w - 1, round((source[0] - left) * sx))
            y0 = min(h - 1, round((source[1] - top) * sy))
            x1 = max(x0 + 1, round((source[2] - left) * sx))
            y1 = max(y0 + 1, round((source[3] - top) * sy))
            content = self._enhance(image.crop(source).resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS))
            fitted = Image.new("RGB", self.dimensions, SPECTRA6_PALETTE[0])
            fitted.paste(content, (x0, y0))
            return fitted, [
                source[0] / image.width, source[1] / image.height,
                source[2] / image.width, source[3] / image.height,
                x0 / w, y0 / h, x1 / w, y1 / h,
            ]
        cropped = image.crop(crop)
        if self.fit_mode == "cover" or (self.crop_scale is not None and self.fit_mode != "contain"):
            fitted = self._enhance(cropped.resize(self.dimensions, Image.Resampling.LANCZOS))
            x, y = 0, 0
            content_width, content_height = self.dimensions
        else:
            contained = ImageOps.contain(
                self._enhance(cropped), self.dimensions, method=Image.Resampling.LANCZOS
            )
            content_width, content_height = contained.size
            x = (self.dimensions[0] - content_width) // 2
            y = (self.dimensions[1] - content_height) // 2
            fitted = Image.new("RGB", self.dimensions, SPECTRA6_PALETTE[0])
            fitted.paste(contained, (x, y))

        w, h = self.dimensions
        mapping = [crop[0] / image.width, crop[1] / image.height,
                   crop[2] / image.width, crop[3] / image.height,
                   x / w, y / h, (x + content_width) / w, (y + content_height) / h]
        return fitted, mapping

    @staticmethod
    def crop_reference(path: Path) -> tuple[bytes, tuple[int, int]]:
        """An oriented thumbnail, without source EXIF or other image metadata."""
        with Image.open(path) as opened:
            original = ImageOps.exif_transpose(opened).convert("RGB")
            size = original.size
            original.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
            output = BytesIO()
            original.save(output, format="JPEG", quality=85)
            return output.getvalue(), size

    def _fit(self, image: Image.Image) -> Image.Image:
        return self._fit_with_mapping(image)[0]

    @staticmethod
    def _edge_colour(photo: Image.Image, bounds: tuple[int, int, int, int],
                     canvas_size: tuple[int, int]) -> int:
        """Vote on one flat panel ink using only photo edges facing the border."""
        x0, y0, x1, y1 = bounds
        w, h = canvas_size
        pw, ph = photo.size
        dx = max(1, round(pw * .04))
        dy = max(1, round(ph * .04))
        # Keep hue when mapping saturated colours such as light sky blue;
        # near-neutral, light regions default to white instead of a colour cast.
        inks = [(i, rgb_to_hsv(*[v / 255 for v in rgb])[0])
                for i, rgb in enumerate(SPECTRA6_PALETTE) if i >= 2]
        sides = []
        if x0 > 0:
            sides.append((0, 0, dx, ph))
        if x1 < w:
            sides.append((pw - dx, 0, pw, ph))
        if y0 > 0:
            sides.append((0, 0, pw, dy))
        if y1 < h:
            sides.append((0, ph - dy, pw, ph))
        votes = [0] * len(SPECTRA6_PALETTE)
        for box in sides:
            # Sample a small strip per side so computation stays bounded.
            strip = photo.crop(box).resize((12, 12), Image.Resampling.BOX)
            for rgb in _pixel_values(strip):
                hue, saturation, value = rgb_to_hsv(*[v / 255 for v in rgb])
                if value < .29 or (saturation < .20 and value < .37):
                    ink = 1
                elif saturation < .20:
                    ink = 0
                else:
                    ink = min(inks, key=lambda item: min(abs(item[1] - hue), 1 - abs(item[1] - hue)))[0]
                votes[ink] += 1
        best = max(range(len(votes)), key=votes.__getitem__)
        # Don't impose a strong accent colour if the relevant edges disagree.
        return best if sum(votes) and votes[best] >= .55 * sum(votes) else 0

    def quantize(self, source: bytes) -> Image.Image:
        with Image.open(BytesIO(source)) as opened:
            fitted, mapping = self._fit_with_mapping(opened)
            w, h = self.dimensions
            bounds = tuple(round(a * b) for a, b in zip(mapping[4:], (w, h, w, h)))
            has_border = bounds != (0, 0, w, h)
            border_ink = 0
            if has_border and self.smart_border == "auto":
                # Sample the actual visible source edges, before auto contrast,
                # saturation, tone/gamut mapping or dithering can change hue.
                oriented = ImageOps.exif_transpose(opened).convert("RGB")
                sw, sh = oriented.size
                source_bounds = tuple(round(a * b) for a, b in zip(mapping[:4], (sw, sh, sw, sh)))
                border_ink = self._edge_colour(oriented.crop(source_bounds), bounds, self.dimensions)
        palette = self._palette_image()
        if not self.dither or self.dither_strength == 0:
            result = fitted.quantize(palette=palette, dither=Image.Dither.NONE)
        elif self.dither_engine == "hq":
            result = quantize_hq(fitted, self.dither_strength)
        else:
            if self.dither_strength < 100:
                nearest = fitted.quantize(palette=palette, dither=Image.Dither.NONE).convert("RGB")
                fitted = Image.blend(nearest, fitted, self.dither_strength / 100)
            result = fitted.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG)
        if has_border:
            # Force every padding pixel to the selected wire ink, regardless
            # of fit mode, converter, strength or manual crop. Dithering may
            # not alter the border, and changing the fill leaves photo pixels
            # and crop geometry untouched.
            x0, y0, x1, y1 = bounds
            for box in ((0, 0, w, y0), (0, y1, w, h), (0, y0, x0, y1), (x1, y0, w, y1)):
                result.paste(border_ink, box)
        result.info[PREVIEW_MAPPING_KEY] = json.dumps(mapping, separators=(",", ":"))
        return result

    @staticmethod
    def preview_mapping(png_path: Path) -> str | None:
        try:
            with Image.open(png_path) as image:
                value = image.info.get(PREVIEW_MAPPING_KEY)
                return value if isinstance(value, str) else None
        except OSError:
            return None

    def render_png(self, source: bytes, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        image = self.quantize(source)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text(PREVIEW_MAPPING_KEY, image.info[PREVIEW_MAPPING_KEY])
        image.save(temporary, format="PNG", optimize=True, pnginfo=metadata)
        temporary.replace(destination)

    @staticmethod
    def png_to_raw(png_path: Path, destination: Path) -> None:
        with Image.open(png_path) as opened:
            image = opened.convert("P")
            pixels = image.tobytes()
        packed = bytearray((len(pixels) + 1) // 2)
        for index in range(0, len(pixels), 2):
            high = pixels[index] & 0x0F
            low = pixels[index + 1] & 0x0F if index + 1 < len(pixels) else 0
            packed[index // 2] = (high << 4) | low
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".tmp")
        temporary.write_bytes(packed)
        temporary.replace(destination)
