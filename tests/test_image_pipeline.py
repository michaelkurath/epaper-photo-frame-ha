from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from frame_app.image_pipeline import (
    ImagePipeline,
    SMART_DEFAULT_UNUSED_PERCENT,
    SPECTRA6_PALETTE,
)


def image_pixels(image: Image.Image):
    flattened = getattr(image, "get_flattened_data", None)
    return flattened() if flattened is not None else image.getdata()


def source_image() -> bytes:
    image = Image.new("RGB", (80, 60))
    for y in range(image.height):
        for x in range(image.width):
            image.putpixel((x, y), (x * 3, y * 4, (x + y) * 2))
    buffer = BytesIO()
    image.save(buffer, "JPEG")
    return buffer.getvalue()


class ImagePipelineTests(unittest.TestCase):
    def test_fill_centres_a_high_face_without_adding_borders(self) -> None:
        image = Image.new("RGB", (400, 600), "blue")
        detector = lambda _: [(0.25, 0.08, 0.75, 0.34)]
        pipeline = ImagePipeline((800, 480), fit_mode="cover", face_detector=detector)
        crop = pipeline._crop_box(image)
        self.assertLessEqual(crop[1], 0.08 * 600)
        self.assertGreaterEqual(crop[3], 0.34 * 600)
        self.assertEqual(crop[3] - crop[1], 240)
        fitted, mapping = pipeline._fit_with_mapping(image)
        self.assertEqual(fitted.size, (800, 480))
        self.assertEqual(mapping[4:], [0, 0, 1, 1])

    def test_smart_zooms_out_only_enough_to_keep_group_faces(self) -> None:
        image = Image.new("RGB", (560, 320), "blue")
        faces = [(0.10, 0.25, 0.24, 0.60), (0.75, 0.28, 0.87, 0.63)]
        pipeline = ImagePipeline((480, 800), fit_mode="smart", face_detector=lambda _: faces)
        x0, _, x1, _ = pipeline._crop_box(image)
        self.assertLessEqual(x0, round(.10 * image.width))
        self.assertGreaterEqual(x1, round(.87 * image.width))
        self.assertLess(x1 - x0, image.width)
        self.assertGreater(x1 - x0, 480 / 800 * image.height / .85)

    def test_smart_preserves_a_tall_photo_if_no_face_can_be_found(self) -> None:
        image = Image.new("RGB", (360, 640), "blue")
        pipeline = ImagePipeline((800, 480), fit_mode="smart", face_detector=lambda _: [])
        self.assertEqual(pipeline._crop_box(image), (0, 0, 360, 640))
        _, mapping = pipeline._fit_with_mapping(image)
        self.assertEqual(mapping[:4], [0, 0, 1, 1])
        self.assertGreater(mapping[4], 0)

    def test_manual_selection_can_extend_beyond_the_photo(self) -> None:
        original = Image.new("RGB", (1200, 900), (220, 30, 30))
        with self.subTest("overhang to the bottom right"):
            pipeline = ImagePipeline((800, 480), fit_mode="smart", focus_point=(1, 1), crop_scale=.5)
            self.assertEqual(pipeline._crop_box(original), (900, 720, 1500, 1080))
            fitted, mapping = pipeline._fit_with_mapping(original)
            self.assertEqual(fitted.size, (800, 480))
            self.assertEqual(mapping, [.75, .8, 1., 1., 0., 0., .5, .5])
            source = BytesIO()
            original.save(source, format="PNG")
            quantized = pipeline.quantize(source.getvalue())
            self.assertEqual(set(quantized.crop((400, 0, 800, 480)).getdata()), {0})
            self.assertEqual(set(quantized.crop((0, 240, 800, 480)).getdata()), {0})
            self.assertNotEqual(quantized.getpixel((150, 150)), 0)
        with self.subTest("overhang to the upper left"):
            pipeline = ImagePipeline((480, 800), fit_mode="cover", focus_point=(0, 0), crop_scale=.5)
            self.assertEqual(pipeline._crop_box(original), (-135, -225, 135, 225))
        with self.subTest("whole image ignores manually saved crop"):
            pipeline = ImagePipeline((800, 480), fit_mode="contain", focus_point=(1, 1), crop_scale=.5)
            self.assertEqual(pipeline._crop_box(original), (0, 0, 1200, 900))

    def test_manual_crop_larger_than_cover_can_fit_the_whole_portrait(self) -> None:
        original = Image.new("RGB", (400, 600), (220, 30, 30))
        pipeline = ImagePipeline((800, 480), focus_point=(.5, .5), crop_scale=2.5)
        self.assertEqual(pipeline._crop_box(original), (-300, 0, 700, 600))
        fitted, mapping = pipeline._fit_with_mapping(original)
        self.assertEqual(mapping, [0., 0., 1., 1., .3, 0., .7, 1.])
        self.assertEqual(fitted.getpixel((239, 240)), (255, 255, 255))
        self.assertEqual(fitted.getpixel((560, 240)), (255, 255, 255))
        self.assertNotEqual(fitted.getpixel((400, 479)), (255, 255, 255))

    def test_smart_border_uses_adjacent_photo_edges_without_changing_crop_or_pixels(self):
        # Sky-coloured edges with a contrasting red centre: this should pick
        # blue from the edges, not a colour from the dominant central subject.
        original = Image.new("RGB", (300, 600), (128, 194, 232))
        original.paste((220, 30, 30), (30, 0, 270, 600))
        source = BytesIO()
        original.save(source, "PNG")
        for strength in (0, 50, 100):
            with self.subTest(strength=strength):
                options = dict(fit_mode="smart", dither_strength=strength, face_detector=lambda _: [])
                default = ImagePipeline((800, 480), **options).quantize(source.getvalue())
                coloured = ImagePipeline((800, 480), smart_border="auto", **options).quantize(source.getvalue())
                key = "frame_preview_mapping"
                self.assertEqual(default.info[key], coloured.info[key])
                x0, y0, x1, y1 = (round(v * axis) for v, axis in zip(
                    json.loads(default.info[key])[4:], (800, 480, 800, 480)
                ))
                self.assertGreater(x0, 0)
                self.assertEqual(coloured.crop((x0, y0, x1, y1)).tobytes(),
                                 default.crop((x0, y0, x1, y1)).tobytes())
                self.assertEqual(set(image_pixels(default.crop((0, 0, x0, 480)))), {0})
                self.assertEqual(set(image_pixels(coloured.crop((0, 0, x0, 480)))), {4})
                self.assertEqual(set(image_pixels(coloured.crop((x1, 0, 800, 480)))), {4})

    def test_edge_ink_falls_back_on_conflicting_edges_in_smart_and_contain(self):
        original = Image.new("RGB", (300, 600), (220, 30, 30))
        original.paste((25, 80, 190), (150, 0, 300, 600))
        source = BytesIO()
        original.save(source, "PNG")
        for fit in ("smart", "contain"):
            with self.subTest(fit=fit):
                image = ImagePipeline((800, 480), fit_mode=fit, smart_border="auto",
                                      face_detector=lambda _: [], dither=False).quantize(source.getvalue())
                self.assertEqual(image.getpixel((0, 0)), 0)
                self.assertEqual(image.getpixel((799, 0)), 0)

    def test_border_selected_for_contain_and_manual_cover_at_all_strengths(self):
        original = Image.new("RGB", (30, 60), (128, 194, 232))
        source = BytesIO()
        original.save(source, "PNG")
        for fit, manual in (("smart", {}), ("contain", {}),
                            ("cover", {"focus_point": (.5, .5), "crop_scale": 3})):
            for strength in (0, 50, 100):
                with self.subTest(fit=fit, strength=strength):
                    options = dict(dimensions=(80, 48), fit_mode=fit,
                                   dither_strength=strength, face_detector=lambda _: [], **manual)
                    white = ImagePipeline(smart_border="white", **options).quantize(source.getvalue())
                    auto = ImagePipeline(smart_border="auto", **options).quantize(source.getvalue())
                    self.assertEqual(white.info, auto.info)
                    x0, y0, x1, y1 = (round(v * d) for v, d in zip(
                        json.loads(white.info["frame_preview_mapping"])[4:], (80, 48, 80, 48)))
                    self.assertGreater(x0, 0)
                    self.assertLess(x1, 80)
                    for image, ink in ((white, 0), (auto, 4)):
                        for box in ((0, 0, 80, y0), (0, y1, 80, 48),
                                    (0, y0, x0, y1), (x1, y0, 80, y1)):
                            if box[2] > box[0] and box[3] > box[1]:
                                self.assertEqual(set(image_pixels(image.crop(box))), {ink})
                    self.assertEqual(white.crop((x0, y0, x1, y1)).tobytes(),
                                     auto.crop((x0, y0, x1, y1)).tobytes())

    def test_white_and_auto_overwrite_converter_artifacts_in_all_padding(self):
        original = Image.new("RGB", (30, 60), (128, 194, 232))
        source = BytesIO()
        original.save(source, "PNG")
        # Deliberately simulate a converter that paints every pixel yellow,
        # including nominally white padding. Only photo pixels may remain.
        def contaminated(image, strength):
            result = Image.new("P", image.size, 3)
            result.putpalette(ImagePipeline._palette_image().getpalette())
            return result
        for mode, ink in (("white", 0), ("auto", 4)):
            with patch("frame_app.image_pipeline.quantize_hq", contaminated):
                result = ImagePipeline((80, 48), fit_mode="contain", smart_border=mode,
                                       dither_engine="hq").quantize(source.getvalue())
            self.assertEqual(set(image_pixels(result.crop((0, 0, 28, 48)))), {ink})
            self.assertEqual(set(image_pixels(result.crop((52, 0, 80, 48)))), {ink})
            self.assertEqual(result.getpixel((40, 24)), 3)

    def test_auto_border_samples_unenhanced_source_not_contrast_shifted_photo(self):
        original = Image.new("RGB", (30, 60), (128, 194, 232))
        source = BytesIO()
        original.save(source, "PNG")
        with patch.object(ImagePipeline, "_enhance", side_effect=lambda image: Image.new("RGB", image.size, (220, 30, 30))):
            result = ImagePipeline((80, 48), fit_mode="contain", smart_border="auto",
                                   dither=False).quantize(source.getvalue())
        self.assertEqual(result.getpixel((0, 24)), 4)
        self.assertEqual(result.getpixel((40, 24)), 2)

    def test_auto_border_leaves_borderless_smart_render_identical(self):
        original = Image.new("RGB", (800, 480), "blue")
        source = BytesIO()
        original.save(source, "PNG")
        options = dict(fit_mode="smart", face_detector=lambda _: [])
        first = ImagePipeline((800, 480), **options).quantize(source.getvalue())
        second = ImagePipeline((800, 480), smart_border="auto", **options).quantize(source.getvalue())
        self.assertEqual(first.tobytes(), second.tobytes())

    def test_fill_honours_an_explicit_manual_focus_without_face_detection(self) -> None:
        image = Image.new("RGB", (400, 600), "blue")
        with patch.object(ImagePipeline, "_detect_faces_opencv", side_effect=AssertionError("unexpected face detection")):
            pipeline = ImagePipeline((800, 480), fit_mode="cover", focus_point=(.5, .82))
            self.assertEqual(pipeline._crop_box(image), (0, 360, 400, 600))

    def test_preview_mapping_describes_the_exact_crop_and_letterbox(self) -> None:
        image = Image.new("RGB", (400, 600), "blue")
        source = BytesIO()
        image.save(source, "PNG")
        pipeline = ImagePipeline((800, 480), fit_mode="smart", focus_point=(.5, .25))
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "frame.png"
            pipeline.render_png(source.getvalue(), output)
            mapping = json.loads(pipeline.preview_mapping(output))
            self.assertEqual(mapping[:2], [0, 9 / 600])
            self.assertLess(mapping[3], .5)
            self.assertGreater(mapping[4], 0)
            self.assertEqual(mapping[5], 0)
            self.assertEqual(mapping[7], 1)

    def test_rotated_detection_maps_back_to_the_original_coordinates(self) -> None:
        box = ImagePipeline._unrotate_box((70, 70, 100, 100), (200, 160), (240, 240), 22)
        x0, y0, x1, y1 = box
        self.assertAlmostEqual((x0 + x1) / 2, .5)
        self.assertAlmostEqual((y0 + y1) / 2, .5)
        self.assertGreater(x1 - x0, .5)
        self.assertGreater(y1 - y0, .625)

    def test_renders_exact_dimensions_and_palette(self) -> None:
        with TemporaryDirectory() as temporary:
            pipeline = ImagePipeline((120, 160), fit_mode="contain", dither=True)
            output = Path(temporary) / "frame.png"
            pipeline.render_png(source_image(), output)
            with Image.open(output) as rendered:
                self.assertEqual(rendered.size, (120, 160))
                rgb = rendered.convert("RGB")
                self.assertTrue(
                    set(image_pixels(rgb)).issubset(set(SPECTRA6_PALETTE))
                )

    def test_raw_output_packs_two_pixels_per_byte(self) -> None:
        with TemporaryDirectory() as temporary:
            pipeline = ImagePipeline((120, 160), fit_mode="cover", dither=False)
            png = Path(temporary) / "frame.png"
            raw = Path(temporary) / "frame.raw"
            pipeline.render_png(source_image(), png)
            pipeline.png_to_raw(png, raw)
            self.assertEqual(raw.stat().st_size, 120 * 160 // 2)

    def test_7_3_inch_landscape_render_has_exact_panel_geometry_and_raw_size(self) -> None:
        with TemporaryDirectory() as temporary:
            pipeline = ImagePipeline((800, 480), fit_mode="smart", dither=True)
            png = Path(temporary) / "p073-frame.png"
            raw = Path(temporary) / "p073-frame.raw"
            pipeline.render_png(source_image(), png)
            pipeline.png_to_raw(png, raw)
            with Image.open(png) as rendered:
                self.assertEqual(rendered.size, (800, 480))
                self.assertTrue(
                    set(image_pixels(rendered.convert("RGB"))).issubset(
                        set(SPECTRA6_PALETTE)
                    )
                )
            self.assertEqual(raw.stat().st_size, 192_000)

    def test_13_3_inch_portrait_render_keeps_existing_raw_format(self) -> None:
        with TemporaryDirectory() as temporary:
            pipeline = ImagePipeline((1200, 1600), fit_mode="contain", dither=False)
            png = Path(temporary) / "p133-frame.png"
            raw = Path(temporary) / "p133-frame.raw"
            pipeline.render_png(source_image(), png)
            pipeline.png_to_raw(png, raw)
            with Image.open(png) as rendered:
                self.assertEqual(rendered.size, (1200, 1600))
            self.assertEqual(raw.stat().st_size, 960_000)

    def test_dither_strength_produces_distinct_quality_levels(self) -> None:
        outputs = []
        for strength in (0, 50, 100):
            pipeline = ImagePipeline(
                (120, 160),
                fit_mode="contain",
                dither=strength > 0,
                dither_strength=strength,
            )
            outputs.append(pipeline.quantize(source_image()).convert("RGB").tobytes())
        self.assertNotEqual(outputs[0], outputs[1])
        self.assertNotEqual(outputs[1], outputs[2])

    def test_rejects_invalid_dither_strength(self) -> None:
        with self.assertRaises(ValueError):
            ImagePipeline((100, 100), dither_strength=101)

    def test_smart_crop_uses_manual_focus(self) -> None:
        image = Image.new("RGB", (200, 100), "red")
        for x in range(100, 200):
            for y in range(100):
                image.putpixel((x, y), (0, 0, 255))
        pipeline = ImagePipeline(
            (100, 100), fit_mode="smart", dither=False, focus_point=(0.85, 0.5)
        )
        fitted = pipeline._fit(image)
        red, _, blue = fitted.resize((1, 1)).getpixel((0, 0))
        self.assertGreater(blue, red)

    def test_smart_crop_contains_image_when_faces_do_not_fit(self) -> None:
        image = Image.new("RGB", (300, 100), "blue")
        detector = lambda _: [(0.02, 0.1, 0.20, 0.9), (0.80, 0.1, 0.98, 0.9)]
        pipeline = ImagePipeline(
            (100, 160), fit_mode="smart", dither=False, face_detector=detector
        )
        fitted = pipeline._fit(image)
        self.assertEqual(fitted.getpixel((50, 0)), SPECTRA6_PALETTE[0])
        self.assertEqual(fitted.getpixel((50, 159)), SPECTRA6_PALETTE[0])

    def test_smart_crop_keeps_full_image_when_screen_usage_is_high(self) -> None:
        image = Image.new("RGB", (100, 110), "blue")
        pipeline = ImagePipeline((100, 100), fit_mode="smart", dither=False)
        fitted = pipeline._fit(image)
        self.assertEqual(fitted.getpixel((0, 50)), SPECTRA6_PALETTE[0])
        self.assertNotEqual(fitted.getpixel((50, 50)), SPECTRA6_PALETTE[0])

    def test_smart_crop_leaves_small_borders_instead_of_full_zoom(self) -> None:
        image = Image.new("RGB", (200, 100), "blue")
        pipeline = ImagePipeline(
            (100, 100),
            fit_mode="smart",
            dither=False,
            face_detector=lambda _: [],
        )
        fitted = pipeline._fit(image)
        self.assertEqual(SMART_DEFAULT_UNUSED_PERCENT, 15)
        self.assertEqual(pipeline.smart_target_coverage, 0.85)
        self.assertEqual(fitted.getpixel((50, 0)), SPECTRA6_PALETTE[0])
        self.assertNotEqual(fitted.getpixel((50, 50)), SPECTRA6_PALETTE[0])

    def test_allowed_unused_percentage_controls_zoom_amount(self) -> None:
        image = Image.new("RGB", (200, 100), "blue")
        borderless = ImagePipeline(
            (100, 100),
            fit_mode="smart",
            dither=False,
            smart_unused_percent=0,
            face_detector=lambda _: [],
        )._fit(image)
        gentle = ImagePipeline(
            (100, 100),
            fit_mode="smart",
            dither=False,
            smart_unused_percent=30,
            face_detector=lambda _: [],
        )._fit(image)
        self.assertNotEqual(borderless.getpixel((50, 0)), SPECTRA6_PALETTE[0])
        self.assertEqual(gentle.getpixel((50, 0)), SPECTRA6_PALETTE[0])

    def test_rejects_invalid_unused_percentage(self) -> None:
        with self.assertRaises(ValueError):
            ImagePipeline((100, 100), fit_mode="smart", smart_unused_percent=41)

    def test_alpine_opencv_without_data_module_falls_back_safely(self) -> None:
        class EmptyClassifier:
            def __init__(self, _: str) -> None:
                pass

            @staticmethod
            def empty() -> bool:
                return True

        fake_cv2 = SimpleNamespace(CascadeClassifier=EmptyClassifier)
        with patch.dict(sys.modules, {"cv2": fake_cv2}):
            faces = ImagePipeline._detect_faces_opencv(
                Image.new("RGB", (100, 100), "white")
            )
        self.assertEqual(faces, [])


if __name__ == "__main__":
    unittest.main()
