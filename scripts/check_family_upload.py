"""Integration test of both containers' separate ingress and upload boundaries."""
import base64
import json
import subprocess
import sys
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

from PIL import Image

VARIANT = int(sys.argv[1]) if len(sys.argv) > 1 else 7
CONTAINER, HOST_PORT, LAN_PORT, OTHER_LAN_PORT, DEVICE_TOKEN = {
    7: ("epaper-photo-frame-ha-ci", 8080, 18080, 18081, "synthetic-ee04-token-for-ci"),
    13: ("epaper-photo-frame-ha-13-3-ci", 8081, 18081, 18080, "synthetic-ee02-token-for-ci"),
}[VARIANT]

# Requests inside the container to the loopback API stand in for authorized
# ingress. Family requests below travel through the real Nginx LAN listener.
def admin(path, method="GET", payload=None):
    script = """
import json,sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen
path, method, payload = sys.argv[1:]
req = Request("http://127.0.0.1:8000"+path,
              None if payload == "null" else payload.encode(),
              {"Content-Type": "application/json"}, method=method)
try:
    with urlopen(req, timeout=15) as r: print(json.dumps([r.status, r.read().decode()]))
except HTTPError as e:
    with e: print(json.dumps([e.code, e.read().decode()]))
"""
    status, raw = json.loads(subprocess.check_output([
        "docker", "exec", CONTAINER, "/opt/venv/bin/python", "-c",
        script, path, method, json.dumps(payload),
    ], text=True))
    return status, json.loads(raw) if raw else None


def lan(path, method="GET", body=None, token=None, port=LAN_PORT):
    headers = {"Content-Type": "image/png"} if body else {}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(f"http://127.0.0.1:{port}" + path, body, headers, method=method), timeout=15) as r:
            return r.status, r.read()
    except HTTPError as e:
        with e:
            return e.code, e.read()


def sample(color):
    buffer = BytesIO()
    Image.new("RGB", (500, 300), color).save(buffer, format="PNG")
    return buffer.getvalue()


assert lan("/family-upload")[0] == 200
code, initial = admin("/api/local-photos")
assert code == 200 and initial["upload_port_hint"] == HOST_PORT and not initial["photos"]
assert lan("/api/local-photos")[0] == 404
for slot in ("first", "second"):
    assert lan("/api/albums/" + slot, "DELETE")[0] == 404
assert lan("/api/local-photos/invite", "POST")[0] == 404
assert lan("/api/family-upload", "POST", sample("orange"))[0] in {401, 403, 404}

code, link = admin("/api/local-photos/invite", "POST", {"base_url": f"http://192.168.1.55:{HOST_PORT}"})
assert code in {200, 201}, (code, link)
parsed = urlparse(link["url"])
assert parsed.path == "/family-upload" and not parsed.query and parsed.port == HOST_PORT
token = parse_qs(parsed.fragment)["token"][0]
with Image.open(BytesIO(base64.b64decode(link["qr_png_data_url"].split(",", 1)[1], validate=True))) as im:
    assert im.format == "PNG"
assert lan("/api/family-upload", "POST", sample("orange"), DEVICE_TOKEN)[0] in {401, 403}
code, raw = lan("/api/family-upload", "POST", sample("orange"), token)
assert code in {200, 201}, (code, raw[:300])
uploaded = json.loads(raw)
assert lan("/api/family-upload", "POST", sample("orange"), token, port=OTHER_LAN_PORT)[0] == 401
assert lan("/api/device/config", token=token)[0] == 401
assert lan("/api/local-photos/" + uploaded["id"], "DELETE", token=token)[0] == 404

code, state = admin("/api/local-photos")
assert code == 200 and state["used_bytes"] > 0
assert uploaded["id"] in [x["id"] for x in state["photos"]]
assert token not in json.dumps(state)
for slot in ("first", "second"):
    code, status = admin("/api/albums/" + slot, "DELETE")
    assert code == 200, (code, status)
    assert not status["albums"][0 if slot == "first" else 1]["configured"]
    assert uploaded["id"] in [x["id"] for x in admin("/api/local-photos")[1]["photos"]]
code, _ = admin("/api/local-photos/" + uploaded["id"], "DELETE")
assert code in {200, 204}, code
code, state = admin("/api/local-photos")
assert code == 200 and state["used_bytes"] == 0 and not state["photos"]
assert admin("/api/local-photos/invite", "DELETE")[0] in {200, 204}
assert lan("/api/family-upload", "POST", sample("blue"), token)[0] in {401, 403, 404}
print(f"{VARIANT}: real QR, separate upload ports and tokens, deletion, revocation and ingress boundaries passed.")
