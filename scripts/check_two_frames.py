"""Black-box smoke test for two local app instances with synthetic photos."""

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(port, path, token=None, method="GET", payload=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    body = json.dumps(payload).encode() if payload is not None else None
    req = Request(f"http://127.0.0.1:{port}{path}", body, headers, method=method)
    try:
        with urlopen(req, timeout=60) as response:
            return response.status, response.headers, response.read()
    except HTTPError as exc:
        return exc.code, exc.headers, exc.read()


FIRST, SECOND = 18080, 18081
FIRST_TOKEN, SECOND_TOKEN = "synthetic-ee04-token-for-ci", "synthetic-ee02-token-for-ci"
PROFILES = (
    (FIRST, FIRST_TOKEN, SECOND_TOKEN, "spectra_7_3_ee04", 800, 480, 4),
    (SECOND, SECOND_TOKEN, FIRST_TOKEN, "spectra_13_3_ee02", 1200, 1600, 7),
)

for port, token, other, model, width, height, hours in PROFILES:
    code, _, body = request(port, "/api/device/config", token)
    assert code == 200, (port, code, body)
    config = json.loads(body)
    assert config["protocol_version"] == 1
    assert (config["display_model"], config["width"], config["height"]) == (model, width, height)
    assert config["raw_size_bytes"] == width * height // 2
    assert config["frame_interval_seconds"] == hours * 3600
    assert request(port, "/api/device/config", other)[0] == 401
    for endpoint in (
        "/api/albums/first", "/api/albums/second", "/api/photo-queue", "/api/schedule",
        "/api/frame-status", "/api/slideshow", "/api/slideshow/current.png", "/api/slideshow/next.png",
        "/api/frame/crop-source.jpg?photo_id=synthetic", "/api/frame/select",
        "/api/photos", "/api/photos/synthetic/thumbnail.jpg", "/api/photos/synthetic/favorite",
        "/api/photo-queue/order", "/api/local-photos", "/api/local-photos/invite",
    ):
        for method in ("GET", "PUT", "DELETE"):
            assert request(port, endpoint, token, method)[0] == 404, (port, endpoint, method)


def next_frame(port, token, width, height):
    code, headers, raw = request(port, "/api/device/next.raw", token, "POST")
    assert code == 200, (port, code, raw[:300])
    num_bytes = width * height // 2
    assert len(raw) == num_bytes == int(headers["X-Frame-Bytes"])
    assert (int(headers["X-Frame-Width"]), int(headers["X-Frame-Height"])) == (width, height)
    return headers["X-Frame-Id"], raw


def confirm(port, token, device_id, frame_id):
    code, _, body = request(port, "/api/device/report", token, "POST", {
        "device_id": device_id, "status": "displayed", "frame_id": frame_id,
    })
    assert code == 200 and json.loads(body)["accepted"] is True, (port, code, body)


first_id, first_photo = next_frame(FIRST, FIRST_TOKEN, 800, 480)
second_id, second_photo = next_frame(SECOND, SECOND_TOKEN, 1200, 1600)
assert first_id.startswith("queue-") and second_id.startswith("queue-")
assert first_id != second_id
confirm(SECOND, SECOND_TOKEN, "ee02-test", second_id)
assert next_frame(FIRST, FIRST_TOKEN, 800, 480) == (first_id, first_photo)
second_next_id, second_next_photo = next_frame(SECOND, SECOND_TOKEN, 1200, 1600)
assert second_next_id.startswith("auto-") and second_photo != second_next_photo
confirm(FIRST, FIRST_TOKEN, "ee04-test", first_id)
first_next_id, first_next_photo = next_frame(FIRST, FIRST_TOKEN, 800, 480)
assert first_next_id.startswith("auto-") and first_photo != first_next_photo
assert next_frame(SECOND, SECOND_TOKEN, 1200, 1600) == (second_next_id, second_next_photo)
print("Both apps served their exact RAW sizes. Tokens, settings and queue acknowledgements are isolated.")
