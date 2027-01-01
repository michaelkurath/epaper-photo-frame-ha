"""Local, optional ONNX subject detection; no photo leaves the process."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from threading import Lock
import logging

from PIL import Image

Box = tuple[float, float, float, float]
MODEL_DIR = Path(__file__).parent / "data" / "onnx"
_LOG = logging.getLogger(__name__)
_LOCK = Lock()


@lru_cache(maxsize=2)
def _net(filename: str):
    try:
        import cv2
        net = cv2.dnn.readNetFromONNX(str(MODEL_DIR / filename))
        net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        return net
    except Exception as exc:
        _LOG.warning("Smart Focus model %s unavailable: %s", filename, type(exc).__name__)
        return None


def _iou(a: Box, b: Box) -> float:
    area = lambda x: (x[2]-x[0]) * (x[3]-x[1])
    overlap = max(0., min(a[2], b[2])-max(a[0], b[0])) * max(0., min(a[3], b[3])-max(a[1], b[1]))
    return overlap / max(1e-9, area(a) + area(b) - overlap)


def _face_boxes(scores, boxes) -> list[Box]:
    import numpy as np
    scores, boxes = np.asarray(scores), np.asarray(boxes)
    if scores.ndim != 3 or scores.shape[0] != 1 or scores.shape[-1] != 2 or boxes.shape != (1, scores.shape[1], 4):
        raise ValueError("Unexpected UltraFace output")
    candidates = []
    for score, coords in zip(scores[0, :, 1], boxes[0]):
        if not np.isfinite(score) or score < .70 or not np.isfinite(coords).all():
            continue
        box = tuple(float(v) for v in np.clip(coords, 0, 1))
        if box[2] - box[0] < .015 or box[3] - box[1] < .015:
            continue
        candidates.append((float(score), box))
    picked: list[Box] = []
    # Hard NMS: retain multiple distinct faces, duplicate anchors are removed.
    for _, box in sorted(candidates, key=lambda x: -x[0])[:1000]:
        if all(_iou(box, existing) <= .3 for existing in picked):
            picked.append(box)
            if len(picked) >= 50:
                break
    return picked


def detect_faces(image: Image.Image) -> list[Box] | None:
    """None means unavailable/failed, [] means successful with no confident face."""
    try:
        import numpy as np
        with _LOCK:
            net = _net("ultraface-slim-320.onnx")
            if net is None:
                return None
            rgb = np.asarray(image.convert("RGB").resize((320, 240), Image.Resampling.BILINEAR), dtype=np.float32)
            net.setInput(((rgb - 127.) / 128.).transpose(2, 0, 1)[None])
            scores, boxes = net.forward(["scores", "boxes"])
        return _face_boxes(scores, boxes)
    except Exception as exc:
        _LOG.warning("UltraFace inference failed: %s", type(exc).__name__)
        return None


def _salient_box(output) -> Box | None:
    import numpy as np
    mask = np.asarray(output)
    if mask.shape != (1, 1, 320, 320) or not np.isfinite(mask).all():
        return None
    mask = mask[0, 0]
    # Absolute confidence + contrast: do not amplify a blank/flat mask.
    if float(mask.max()) < .65 or float(mask.max() - mask.min()) < .4:
        return None
    foreground = mask >= max(.55, float(mask.max()) * .65)
    if not .008 <= foreground.mean() <= .85:
        return None
    ys, xs = np.nonzero(foreground)
    # Small quantile trimming ignores isolated false-positive pixels.
    x0, x1 = np.quantile(xs, [.015, .985]) / 320
    y0, y1 = np.quantile(ys, [.015, .985]) / 320
    if x1 <= x0 or y1 <= y0:
        return None
    dx, dy = .08 * (x1-x0), .08 * (y1-y0)
    return (max(0., float(x0-dx)), max(0., float(y0-dy)),
            min(1., float(x1+dx+1/320)), min(1., float(y1+dy+1/320)))


def detect_subject(image: Image.Image) -> Box | None:
    """Return a padded normalized salient-region box, not a person identity."""
    try:
        import numpy as np
        with _LOCK:
            net = _net("u2netp.onnx")
            if net is None:
                return None
            rgb = np.asarray(image.convert("RGB").resize((320, 320), Image.Resampling.BILINEAR), dtype=np.float32) / 255.
            rgb = (rgb - np.array([.485,.456,.406], dtype=np.float32)) / np.array([.229,.224,.225], dtype=np.float32)
            net.setInput(rgb.transpose(2, 0, 1)[None])
            # The pinned rembg export names its fused saliency output 1959.
            output = net.forward("1959")
        return _salient_box(output)
    except Exception as exc:
        _LOG.warning("U2-Net-p inference failed: %s", type(exc).__name__)
        return None
