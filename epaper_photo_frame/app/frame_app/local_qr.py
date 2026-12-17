"""Generate privately shared invitation QR images inside the add-on."""

from base64 import b64encode
from io import BytesIO

import qrcode
from qrcode.exceptions import DataOverflowError
from qrcode.image.pil import PilImage


def qr_data_url(url: str) -> str:
    if not url or len(url.encode("utf-8")) > 512:
        raise ValueError("Upload link is too long")
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=7, border=4)
    qr.add_data(url)
    try:
        qr.make(fit=True)
    except DataOverflowError as exc:
        raise ValueError("Upload link is too long") from exc
    with BytesIO() as buffer:
        qr.make_image(image_factory=PilImage, fill_color="black", back_color="white").save(
            buffer, kind="PNG"
        )
        return "data:image/png;base64," + b64encode(buffer.getvalue()).decode("ascii")
