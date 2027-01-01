#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd)"
primary_image="epaper-photo-frame-ha:ci"
companion_image="epaper-photo-frame-ha-13-3:ci"
primary_container="epaper-photo-frame-ha-ci"
companion_container="epaper-photo-frame-ha-13-3-ci"

cleanup() {
  local status="$?"
  if (( status != 0 )); then
    docker logs "${primary_container}" 2>/dev/null || true
    docker logs "${companion_container}" 2>/dev/null || true
  fi
  docker rm -f "${primary_container}" "${companion_container}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker build --build-arg BUILD_ARCH=amd64 --tag "${primary_image}" "${project_root}/epaper_photo_frame"
docker build --build-arg BUILD_ARCH=amd64 --tag "${companion_image}" "${project_root}/epaper_photo_frame_13_3"

docker run --detach --name "${primary_container}" --publish "127.0.0.1:18080:8080" \
  --env EPAPER_API_TOKEN="synthetic-ee04-token-for-ci" \
  --env EPAPER_DISPLAY_MODEL="spectra_7_3_ee04" --env EPAPER_ORIENTATION="landscape" \
  --env EPAPER_FRAME_INTERVAL_HOURS=4 --env EPAPER_DITHER=false --env EPAPER_FIT_MODE=contain \
  "${primary_image}" >/dev/null
docker run --detach --name "${companion_container}" --publish "127.0.0.1:18081:8080" \
  --env EPAPER_API_TOKEN="synthetic-ee02-token-for-ci" \
  --env EPAPER_FRAME_INTERVAL_HOURS=7 --env EPAPER_DITHER=false --env EPAPER_FIT_MODE=contain \
  "${companion_image}" >/dev/null

wait_for_app() {
  local port="$1"
  for _ in $(seq 1 45); do
    if curl --fail --silent "http://127.0.0.1:${port}/health" | grep --quiet '"status":"ok"'; then
      return 0
    fi
    sleep 1
  done
  return 1
}
wait_for_app 18080
wait_for_app 18081

for container in "${primary_container}" "${companion_container}"; do
  docker exec -i "${container}" /opt/venv/bin/python - <<'PY_CHECK_LOGO'
from io import BytesIO
from urllib.request import urlopen
from PIL import Image

with urlopen("http://127.0.0.1:8000/", timeout=10) as response:
    assert b'src="./forma-logo.png"' in response.read()
with urlopen("http://127.0.0.1:8000/forma-logo.png", timeout=10) as response:
    assert response.headers.get_content_type() == "image/png"
    with Image.open(BytesIO(response.read())) as logo:
        assert logo.size == (320, 320)
        logo.verify()
PY_CHECK_LOGO
done

for container in "${primary_container}" "${companion_container}"; do
  docker exec -i --env PYTHONPATH=/opt/epaper-photo-frame "${container}" /opt/venv/bin/python - <<'PY_ONNX_CHECK'
from PIL import Image, ImageDraw
from frame_app.subject_focus import detect_faces, detect_subject
from frame_app.image_pipeline import ImagePipeline
im = Image.new("RGB", (1200, 600), "gray")
ImageDraw.Draw(im).ellipse((850,130,1140,450),fill="orange",outline="white",width=8)
assert detect_faces(im) == []
box = detect_subject(im)
assert box and box[0] > .6 and box[2] > .9, box
for dimensions in ((480,800), (1200,1600)):
    crop = ImagePipeline(dimensions,fit_mode="smart",smart_focus_engine="onnx")._crop_box(im)
    assert crop[0] > 0 and crop[2] >= 1140, crop
PY_ONNX_CHECK
done

docker exec -i --env PYTHONPATH=/opt/epaper-photo-frame "${primary_container}" \
  /opt/venv/bin/python - /data ee04 red black < "${project_root}/scripts/seed_frame_fixture.py"
docker exec -i --env PYTHONPATH=/opt/epaper-photo-frame "${companion_container}" \
  /opt/venv/bin/python - /data ee02 blue white < "${project_root}/scripts/seed_frame_fixture.py"

python "${project_root}/scripts/check_two_frames.py"

python "${project_root}/scripts/check_family_upload.py" 7
python "${project_root}/scripts/check_family_upload.py" 13
