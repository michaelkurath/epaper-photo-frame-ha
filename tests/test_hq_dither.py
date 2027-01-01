from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw
from frame_app.image_pipeline import ImagePipeline
from frame_app.hq_dither import quantize_hq, palette


class HQDitherTests(unittest.TestCase):
    def test_exact_ink_indices_at_full_strength(self):
        colours = ["white", "black", "red", "yellow", "blue", "green"]
        im = Image.new("RGB", (60, 10))
        for index, ink in enumerate(colours):
            im.paste(ink if ink != "green" else (0, 255, 0), (index * 10, 0, index * 10 + 10, 10))
        result = quantize_hq(im, 100)
        self.assertEqual([result.getpixel((i * 10 + 5, 5)) for i in range(6)], list(range(6)))
        self.assertEqual(len(palette()), 6)

    def test_real_sizes_and_packing(self):
        im = Image.new("RGB", (300, 200), (128, 178, 230))
        ImageDraw.Draw(im).ellipse((40, 20, 240, 180), fill=(189, 110, 77))
        buf = BytesIO()
        im.save(buf, "PNG")
        for dims in ((800, 480), (1200, 1600)):
            with self.subTest(dimensions=dims), tempfile.TemporaryDirectory() as tmp:
                p = ImagePipeline(dims, fit_mode="contain", dither_engine="hq", dither_strength=100)
                png, raw = Path(tmp) / "photo.png", Path(tmp) / "photo.raw"
                p.render_png(buf.getvalue(), png)
                p.png_to_raw(png, raw)
                with Image.open(png) as rendered:
                    self.assertEqual(rendered.size, dims)
                    self.assertTrue(set(rendered.tobytes()) <= set(range(6)))
                    packed = raw.read_bytes()
                    self.assertEqual(len(packed), dims[0]*dims[1]//2)
                    unpacked = bytes(v for b in packed for v in (b >> 4, b & 15))
                    self.assertEqual(unpacked, rendered.tobytes())
                    import json
                    x0, y0, x1, y1 = (round(v*d) for v, d in zip(
                        json.loads(rendered.info["frame_preview_mapping"])[4:], (*dims, *dims)))
                    for box in ((0, 0, dims[0], y0), (0, y1, dims[0], dims[1]),
                                (0, y0, x0, y1), (x1, y0, dims[0], y1)):
                        if box[2] > box[0] and box[3] > box[1]:
                            self.assertEqual(set(rendered.crop(box).tobytes()), {0})

    def test_real_hq_auto_uses_one_source_ink_on_all_four_padding_sides(self):
        im = Image.new("RGB", (300, 600), (128, 194, 232))
        buf = BytesIO()
        im.save(buf, "PNG")
        with tempfile.TemporaryDirectory() as tmp:
            p = ImagePipeline((800, 480), fit_mode="cover", smart_border="auto",
                              focus_point=(.5, .5), crop_scale=4,
                              dither_engine="hq", dither_strength=50)
            png, raw = Path(tmp) / "photo.png", Path(tmp) / "photo.raw"
            p.render_png(buf.getvalue(), png)
            p.png_to_raw(png, raw)
            with Image.open(png) as image:
                self.assertEqual(set(image.crop((0, 0, 800, 10)).tobytes()), {4})
                self.assertEqual(set(image.crop((0, 470, 800, 480)).tobytes()), {4})
                self.assertEqual(set(image.crop((0, 0, 10, 480)).tobytes()), {4})
                self.assertEqual(set(image.crop((790, 0, 800, 480)).tobytes()), {4})
                self.assertEqual(bytes(v for b in raw.read_bytes() for v in (b >> 4, b & 15)), image.tobytes())

    def test_disabled_hq_is_identical_to_legacy(self):
        im = Image.new("RGB", (10, 10), (155, 120, 28))
        b = BytesIO()
        im.save(b, "PNG")
        args = dict(dimensions=(60, 40), fit_mode="contain", dither_strength=0)
        self.assertEqual(ImagePipeline(**args, dither_engine="hq").quantize(b.getvalue()).tobytes(),
                         ImagePipeline(**args).quantize(b.getvalue()).tobytes())
