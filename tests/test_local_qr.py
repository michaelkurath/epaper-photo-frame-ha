from base64 import b64decode
from io import BytesIO
from unittest import TestCase

from PIL import Image

from frame_app.local_qr import qr_data_url


class LocalQrTests(TestCase):
    def test_invitation_renders_a_single_high_contrast_png_locally(self):
        link = "http://homeassistant.local:8080/family-upload#token=synthetic"
        data = qr_data_url(link)
        self.assertTrue(data.startswith("data:image/png;base64,"))
        with Image.open(BytesIO(b64decode(data.split(",", 1)[1], validate=True))) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.width, img.height)
            self.assertEqual(set(img.convert("L").tobytes()), {0, 255})
            self.assertEqual(img.getpixel((0, 0)), 255)

    def test_oversize_payload_rejected(self):
        with self.assertRaises(ValueError):
            qr_data_url("x" * 513)
